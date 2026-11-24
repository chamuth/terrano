"""
BeamNG.drive level export: terrain (.ter + .terrain.json + TerrainBlock) and roads (DecalRoad).

Format notes (verified against a shipped level):
- .ter v9: u8 version, u32 size, u16[size^2] heights, u8[size^2] layer map (material index),
  u32 material count, then per material: u8 length + ASCII name. Index = y * size + x.
  World height = TerrainBlock.position.z + value / 65535 * maxHeight.
- Level objects live in NDJSON `items.level.json` files under main/MissionGroup/<group>/,
  each group declared by a SimGroup line in its parent's items file.
- DecalRoad: decal projected onto the terrain (collision comes from the terrain, which is
  why roads must be carved). nodes = [[x, y, z, width], ...], X east, Y north, Z up.
- Terrain/road material names are level-specific: they must exist in the target level.
- Forest (trees, bushes, rocks): one Forest object per level renders every
  forest/<type>.forest4.json file: NDJSON lines {"ctxid", "pos": [x, y, z],
  "rotationMatrix": 3x3 row-major, "scale", "type"}. Item types are TSForestItemData
  datablocks (art/forest/managedItemData.json in the level, or the game's common content).

Coordinate mapping from Terrano (x, height, z) with x/z in [-S/2, S/2]:
    beam_x = x + S/2,  beam_y = z + S/2,  beam_z = height
With squareSize = S / (N - 1), .ter pixel (row r, col c) sits at (c, r) * squareSize, the
same place as Terrano's heightmap pixel, so carved terrain and decals line up.
"""
import json
import os
import shutil
import struct
import uuid
from dataclasses import dataclass, field

import numpy as np
from PIL import Image

TER_VERSION = 9
GROUP_NAME = "terrano"

# Per-class DecalRoad presets (textureLength is a fallback: it comes from the material's texture
# aspect when the asset library is available). Lower renderPriority draws on top, as in stock
# levels (lines 1-2, overlays and edges in between, surfaces 8-30): A over B over C at junctions.
CLASS_DECAL = {
    "A+": dict(drivability=1.0, renderPriority=9, textureLength=10),
    "A": dict(drivability=1.0, renderPriority=10, textureLength=10),
    "B": dict(drivability=1.0, renderPriority=11, textureLength=10),
    "C": dict(drivability=0.5, renderPriority=12, textureLength=48),
}
DECAL_PRIORITY = {"line": 2, "junction": 3, "overlay": 5, "edge": 7, "median": 8,
                  # Mud sections: muddy water over the ruts over the mud surface, all over the dirt edges
                  "mud_water": 3, "ruts": 4, "mud": 6}


@dataclass
class BeamNGExportOptions:
    resolution: int = 0                  # 0 = heightmap resolution (rounded to a power of 2)
    terrain_name: str = "terrano"
    base_material: str = "Grass"
    write_terrain_block: bool = True
    markings: bool = True                # line markings (per-class settings on the Road Network)
    bridges: bool = True                 # MeshRoad decks for bridge spans
    water: bool = True                   # River / WaterBlock / WaterPlane from Water nodes
    roadside: bool = True                # guardrails, poles, signs, lamps from Roadside nodes
    node_tolerance: float = 0.25         # Douglas-Peucker tolerance for MeshRoad / River nodes (m)
    foliage: bool = True                 # write forest/*.forest4.json from Foliage nodes
    forest_mode: str = "replace"         # "replace" the level's forest, or "merge" (keep and add)
    foliage_sink: float = 0.15           # sink instances into the ground (m) to hide gaps on slopes
    grass: bool = True                   # GroundCover objects for Ground Cover layers' Grass presets
    ai_roads: bool = True                # invisible drivable DecalRoads for AI/traffic (see ai_roads())
    road_details: bool = True            # tyre marks, cracks, patches, potholes, dirt (road_details.py)
    ground_decals: bool = True           # Ground Cover layers' Decals over their area (ground_decals.py)
    buildings: bool = True               # lots of Buildings nodes: Prefabs, driveways, pad materials
    ambience: bool = True                # sound zones, tree wind, river ribbons from Ambience nodes
    warnings: list = field(default_factory=list)
    # Asset catalog (src/assets/catalog.AssetCatalog): when given, shapes and forest items are checked
    # against game, mod and project content instead of only the target level's folder.
    catalog: object = None
    texture_set: str = ""                # TerrainBlock materialTextureSet (new levels define their own)
    # Filled by the export: GroundCover billboard material -> level of the preset it came from
    grass_materials: dict = field(default_factory=dict)
    # Optional progress(fraction 0..1, label) callback, called between export stages
    progress: object = None


# ---------------------------------------------------------------------------
# .ter
# ---------------------------------------------------------------------------

MAX_SQUARE_SIZE = 2.0      # m: "Auto" export grids are at least this fine (BeamNG levels use ~1-2 m)
MAX_AUTO_RESOLUTION = 4096


def auto_resolution(n_src, terrain_size):
    """A power of two at least the heightmap's, fine enough for MAX_SQUARE_SIZE (up to 4096)."""
    n = int(2 ** np.round(np.log2(n_src)))
    while n < MAX_AUTO_RESOLUTION and float(terrain_size) / (n - 1) > MAX_SQUARE_SIZE:
        n *= 2
    return n


def recarve_roads(heightmap, terrain_size, road_entities, masks_out=None):
    """
    Stamp each Road Network's roads (profiles and bridges as generated) into `heightmap`. With a
    `masks_out` list, appends each entity's surface masks at this resolution (None for entities
    without roads), aligned with `road_entities`, for terrain_layer_map(road_masks=...).
    """
    from src.core.road_carving import carve_roads
    hm = np.asarray(heightmap, dtype=np.float32)
    for ent in road_entities:
        net = getattr(ent, "network", None)
        if net is None or not net.roads:
            if masks_out is not None:
                masks_out.append(None)
            continue
        hm, masks = carve_roads(hm, terrain_size, net, ent.class_params(), ent.earthwork_params())
        if masks_out is not None:
            masks_out.append(masks)
    return hm


def write_ter(path, heights_u16, layer_map, materials):
    heights_u16 = np.ascontiguousarray(heights_u16, dtype="<u2")
    layer_map = np.ascontiguousarray(layer_map, dtype=np.uint8)
    n = heights_u16.shape[0]
    assert heights_u16.shape == (n, n) and layer_map.shape == (n, n)
    with open(path, "wb") as f:
        f.write(struct.pack("<BI", TER_VERSION, n))
        f.write(heights_u16.tobytes())
        f.write(layer_map.tobytes())
        f.write(struct.pack("<I", len(materials)))
        for name in materials:
            raw = name.encode("ascii")
            if len(raw) > 255:
                raise ValueError(f"Material name too long: {name}")
            f.write(struct.pack("<B", len(raw)) + raw)


def read_ter(path):
    with open(path, "rb") as f:
        version, n = struct.unpack("<BI", f.read(5))
        heights = np.frombuffer(f.read(n * n * 2), dtype="<u2").reshape(n, n)
        layers = np.frombuffer(f.read(n * n), dtype=np.uint8).reshape(n, n)
        (count,) = struct.unpack("<I", f.read(4))
        materials = []
        for _ in range(count):
            (length,) = struct.unpack("<B", f.read(1))
            materials.append(f.read(length).decode("ascii"))
    return {"version": version, "size": n, "heights": heights, "layers": layers,
            "materials": materials}


def quantize_heights(heightmap, signature=True):
    """Float heights -> (u16 array, position_z, maxHeight). With `signature`, the lowest bits carry
    Terrano's hidden signature (core/watermark.py: at most one step, maxHeight / 65535, per sample)."""
    hm = np.asarray(heightmap, dtype=np.float64)
    z0 = float(hm.min())
    span = float(hm.max()) - z0
    max_height = float(np.ceil(max(span, 1.0) * 1.01 + 1.0))
    v = (hm - z0) / max_height * 65535.0
    if signature and v.ndim == 2 and v.shape[0] == v.shape[1]:
        from src.core.watermark import embed_heights
        return embed_heights(v), z0, max_height
    return np.clip(np.rint(v), 0, 65535).astype("<u2"), z0, max_height


# ---------------------------------------------------------------------------
# Roads
# ---------------------------------------------------------------------------

def simplify_polyline(points, tolerance, return_mask=False):
    """Douglas-Peucker on (N, D) points; always keeps both ends."""
    pts = np.asarray(points, dtype=np.float64)
    if len(pts) < 3:
        return (pts, np.ones(len(pts), bool)) if return_mask else pts
    keep = np.zeros(len(pts), dtype=bool)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        i, j = stack.pop()
        if j - i < 2:
            continue
        a, b = pts[i], pts[j]
        ab = b - a
        denom = max(float(ab @ ab), 1e-12)
        seg = pts[i + 1:j]
        t = np.clip((seg - a) @ ab / denom, 0.0, 1.0)
        d = np.linalg.norm(seg - (a + t[:, None] * ab), axis=1)
        k = int(np.argmax(d))
        if d[k] > tolerance:
            m = i + 1 + k
            keep[m] = True
            stack += [(i, m), (m, j)]
    return (pts[keep], keep) if return_mask else pts[keep]


def to_beam_xyz(points_xz, heights, size):
    return np.column_stack([points_xz[:, 0] + size / 2.0, points_xz[:, 1] + size / 2.0,
                            np.asarray(heights, dtype=np.float64)])


# Edge decal centre beyond the surface edge, in decal widths. Stock east_coast_usa centres its 2 m
# ECA_road_edge_dirt/grass decals 1.0-1.2 m outside the asphalt (the decal lies on the verge); 0.45
# tucks the hard edge 5% of the width under the surface so no seam shows.
EDGE_DECAL_OUTSET = 0.45


def offset_polyline(points, offset):
    """Polyline (N, 2) shifted sideways by `offset` (positive = left of travel direction); `offset`
    may be one value per point."""
    pts = np.asarray(points, dtype=np.float64)
    off = np.asarray(offset, np.float64)
    if len(pts) < 2 or (off.ndim == 0 and float(off) == 0.0):
        return pts.copy()
    t = np.gradient(pts, axis=0)
    t /= np.maximum(np.linalg.norm(t, axis=1, keepdims=True), 1e-12)
    normal = np.column_stack([-t[:, 1], t[:, 0]])
    return pts + normal * (off.reshape(-1, 1) if off.ndim else off)


# DecalRoad node spacing. BeamNG runs a spline through the nodes, so a few evenly spaced nodes
# reproduce a curve; dense or uneven ones (a node every metre or two around a bend, closer than the
# decal's width) make the spline and the decal's cross-sections fold over each other.
DECAL_SPLINE_TOLERANCE = 0.5     # m: the spline may stray this far from the arc between nodes
DECAL_MIN_SPACING = 4.0          # m (or 0.75 x the decal width, whichever is larger)
DECAL_SPACING_GROWTH = 0.3       # node spacing grows at most this many m per m along the decal
WIDTH_NODE_SPACING = 2.0         # m between nodes where a decal's width changes
DECAL_MAX_SPACING = 30.0         # m on straights (keeps the nodes near the terrain over crests)


def decal_node_positions(points_xz, width=0.0, widths=None):
    """
    Arc-length positions of DecalRoad nodes along a polyline: evenly spread at a spacing that follows
    the curvature (sqrt(8 R tol), the chord whose sagitta is `tol`), clamped between the minimum
    (larger of 4 m and 0.75 x width) and 30 m, and every ~2 m where per-point `widths` change (tapers,
    junction flares). Always includes both ends.
    The spacing changes gradually (each node at most DECAL_SPACING_GROWTH x the distance further on):
    BeamNG lays a Catmull-Rom spline through the nodes, and where a 30 m spacing met a 4 m (or 2 m) one
    it overshot by metres - wavy edge lines and surfaces.
    """
    pts = np.asarray(points_xz, dtype=np.float64)[:, :2]
    s = _arclength(pts)
    length = float(s[-1])
    if widths is not None and np.ndim(widths) > 0 and len(widths):
        width = float(np.median(widths))     # junction flares and fans don't widen the spacing
    lo = min(max(DECAL_MIN_SPACING, float(width)), DECAL_MAX_SPACING / 2.0)
    if len(pts) < 3 or length <= min(lo, 2.0 * WIDTH_NODE_SPACING):
        return np.array([0.0, length])
    # Curvature from the change of heading over a window of `lo` metres (smooths sampling noise)
    seg = np.diff(pts, axis=0)
    ok = np.linalg.norm(seg, axis=1) > 1e-9
    heading = np.unwrap(np.arctan2(seg[ok, 1], seg[ok, 0]))
    mid = ((s[:-1] + s[1:]) / 2.0)[ok]
    if len(heading) < 2:
        return np.array([0.0, length])
    grid = np.linspace(0.0, length, max(int(length / 0.5), 2) + 1)
    h = lambda x: np.interp(x, mid, heading)  # noqa: E731
    half = lo / 2.0
    curv = np.abs(h(np.minimum(grid + half, length)) - h(np.maximum(grid - half, 0.0))) / lo
    step = np.clip(np.sqrt(8.0 * DECAL_SPLINE_TOLERANCE / np.maximum(curv, 1e-9)), lo, DECAL_MAX_SPACING)
    floor = lo
    if widths is not None and np.ndim(widths) > 0 and np.ptp(widths) > 0.2:
        # a node every ~2 m where the width changes, so the decal's edges follow its curve
        wg = np.interp(grid, s, np.asarray(widths, np.float64))
        changing = np.abs(np.gradient(wg, grid)) * WIDTH_NODE_SPACING > 0.05
        if changing.any():
            step = np.where(changing, WIDTH_NODE_SPACING, step)
            floor = WIDTH_NODE_SPACING
    # Grade the spacing: the lower envelope of step(y) + growth x |x - y|
    k = DECAL_SPACING_GROWTH
    fwd = np.minimum.accumulate(step - k * grid) + k * grid
    bwd = np.minimum.accumulate((step + k * grid)[::-1])[::-1] - k * grid
    step = np.minimum(step, np.minimum(fwd, bwd))
    # Integrate the node density and spread the nodes evenly over it
    dens = np.concatenate([[0.0], np.cumsum((1.0 / step[:-1] + 1.0 / step[1:]) / 2.0 * np.diff(grid))])
    count = max(int(np.round(dens[-1])), 1)
    count = min(count, max(int(length / floor), 1))     # never closer than the minimum on average
    return np.interp(np.linspace(0.0, dens[-1], count + 1), dens, grid)


def _line_nodes(points_xz, heights, size, width, tolerance=None, lift=0.02, at=None):
    """DecalRoad nodes [x, y, z, width] for a polyline, at arc lengths `at` (default
    decal_node_positions). `width` may be per point (tapers, junction flares): it is interpolated at the
    nodes, and where it changes a node every ~2 m follows its curve."""
    pts = np.asarray(points_xz, dtype=np.float64)
    z = np.asarray(heights, dtype=np.float64)
    per_point = np.ndim(width) > 0
    s = _arclength(pts)
    if at is None:
        at = decal_node_positions(pts, float(np.max(width)) if per_point else width,
                                  widths=width if per_point else None)
    xz = np.column_stack([np.interp(at, s, pts[:, 0]), np.interp(at, s, pts[:, 1])])
    xyz = to_beam_xyz(xz, np.interp(at, s, z), size)
    w = np.interp(at, s, np.asarray(width, np.float64)) if per_point else np.full(len(at), float(width))
    return [[round(float(x), 4), round(float(y), 4), round(float(zz) + lift, 4), round(float(ww), 3)]
            for (x, y, zz), ww in zip(xyz, w)]


def _width_nodes(at, s, width):
    """Node arc lengths `at` plus one every ~2 m where a per-point `width` changes along arc lengths s."""
    if np.ndim(width) == 0 or np.ptp(width) <= 0.2:
        return at
    grid = np.arange(0.0, s[-1], 2.0)
    wg = np.interp(grid, s, np.asarray(width, np.float64))
    changing = np.abs(np.gradient(wg)) > 0.05 if len(wg) > 1 else np.zeros(len(wg), bool)
    if not changing.any():
        return at
    return np.unique(np.concatenate([np.asarray(at, np.float64), grid[changing]]))


def _scalar(v):
    """A float for a scalar or a constant array, else the array."""
    a = np.asarray(v, np.float64)
    if a.ndim == 0:
        return float(a)
    return float(a[0]) if len(a) and np.ptp(a) < 1e-6 else a


def _road_widths(road, p):
    """Per-sample widths of a (drawn) road, or its constant width as a float."""
    w = getattr(road, "widths", None)
    if w is not None and len(w) == len(road.points):
        w = np.asarray(w, np.float64)
        return float(w[0]) if np.ptp(w) < 1e-6 else w
    return float(p.width)


def marking_lines(road, p, materials):
    """[(material, lateral offset)] line markings for one road of class params `p`. Offsets are floats,
    or per-sample arrays on roads whose width changes along them."""
    return [(m, o) for m, o, _keep in _markings(road, p, materials)]


def _markings(road, p, materials):
    """[(material, offset, keep)]: marking_lines with, per line, a bool per sample where it is drawn
    (None = everywhere)."""
    lw = float(materials.get("width", 0.15))
    out = []
    if getattr(road, "kind", "road") == "carriageway":
        # One carriageway of a divided road: edge lines along the inner shoulder (median side, left of
        # travel) and the hard shoulder, dashed lines between the lanes
        w = np.asarray(_road_widths(road, p), np.float64)
        inner = np.asarray(getattr(road, "inner_shoulder", p.inner_shoulder), np.float64)
        block = np.asarray(getattr(road, "lane_block", p.lanes * p.lane_width), np.float64)
        left = w / 2.0 - inner - lw / 2.0
        if getattr(p, "edge_lines", True):
            out.append((materials["edge"], _scalar(left), None))
            out.append((materials["edge"], _scalar(left - block + lw), None))
        lanes = max(int(road.lanes or p.lanes), 1)
        # The lane dividers end where the lanes merge (a lane-drop taper)
        full = np.broadcast_to(block >= lanes * p.lane_width - 0.25, (len(road.points),))
        for k in range(1, lanes):
            out.append((materials["centre_dashed"], _scalar(w / 2.0 - inner - block * k / lanes),
                        None if full.all() else np.array(full)))
        return out
    if getattr(road, "kind", "road") == "ring":
        # A roundabout's ring: its outer and inner edge lines (one-way, no centre line)
        w = np.asarray(_road_widths(road, p), np.float64)
        e = _scalar(w / 2.0 - 0.25 - lw / 2.0)
        return [(materials["edge"], e, None), (materials["edge"], -e, None)]
    if getattr(road, "kind", "road") == "ramp":
        # A one-lane slip road: an edge line on both sides. Its highway side (left of travel) runs
        # alongside the carriageway first (dashed there, like the line between lanes; the
        # carriageway's own edge line stops over that stretch) and is solid from the gore on.
        w = np.asarray(_road_widths(road, p), np.float64)
        s = _arclength(road.points)
        e = w / 2.0 - 0.25 - lw / 2.0
        a0, a1 = road.meta.get("alongside", (0.0, 0.0))
        t0, t1 = road.meta.get("taper", (0.0, 0.0))
        alongside = (s >= a0) & (s <= a1)
        out.append((materials["edge"], _scalar(-e), None))
        out.append((materials["edge"], _scalar(e), ~alongside))
        out.append((materials["centre_dashed"], _scalar(e), alongside & ~((s >= t0) & (s <= t1))))
        return out
    w = _road_widths(road, p)
    style = getattr(p, "centre_line", "None")
    if style == "Solid":
        out.append((materials["centre_solid"], 0.0, None))
    elif style == "Dashed":
        out.append((materials["centre_dashed"], 0.0, None))
    elif style == "Double":
        gap = 0.1 + lw / 2.0
        out += [(materials["centre_solid"], gap, None), (materials["centre_solid"], -gap, None)]
    if getattr(p, "edge_lines", False) and p.width > 2.0:
        e = np.asarray(w, np.float64) / 2.0 - 0.25 - lw / 2.0
        e = float(e) if np.ndim(e) == 0 else e
        out += [(materials["edge"], e, None), (materials["edge"], -e if np.ndim(e) == 0 else -e, None)]
    return out


DEFAULT_MARKINGS = {"centre_solid": "m_line_yellow", "centre_dashed": "m_line_white_discontinue",
                    "edge": "m_line_white", "width": 0.15, "gore": "m_line_white",
                    "give_way": "m_line_white"}


def _over_flags(road, margin=6.0):
    """Per sample: on or within `margin` m of a bridge span (None without bridges)."""
    from src.core.road_carving import bridge_flags
    flags = bridge_flags(road)
    if flags is None or not flags.any():
        return None
    s = _arclength(road.points)
    out = np.zeros(len(flags), bool)
    for a, b in _runs_of(flags):
        out |= (s >= s[a] - margin) & (s <= s[b] + margin)
    return out


def _pieces(a, b, over):
    """
    Split samples a..b (inclusive) where `over` changes: [(first, last, over)]. Neighbouring pieces
    share their end sample so the decals meet without a gap.
    """
    if over is None:
        return [(a, b, False)]
    out, start = [], a
    for k in range(a + 1, b + 1):
        if over[k] != over[k - 1]:
            out.append((start, k, bool(over[start])))
            start = k
    out.append((start, b, bool(over[start])))
    return [p for p in out if p[1] > p[0]]


def _decal(name, group, material, nodes, priority, texture_length, **extra):
    obj = {"name": name, "class": "DecalRoad", "persistentId": str(uuid.uuid4()), "__parent": group,
           "position": nodes[0][:3], "improvedSpline": True, "material": material, "renderPriority": priority,
           "textureLength": texture_length, "nodes": nodes}
    obj.update(extra)
    return obj


def _material_aspect(catalog, material):
    """Height / width of a decal material's texture (along / across the road), or None."""
    import io
    from src.assets.catalog import _resolve_rel
    a = catalog.find("material", material)
    d = catalog.definition(a) if a is not None and a.vpath else None
    if not isinstance(d, dict):
        return None
    for st in d.get("Stages") or []:
        if not isinstance(st, dict):
            continue
        for key in ("baseColorMap", "colorMap", "diffuseMap", "opacityMap"):
            path = st.get(key)
            if not isinstance(path, str) or not path:
                continue
            for p in (path.lstrip("/"), _resolve_rel(path, a.vpath).lstrip("/")):
                try:
                    if catalog.vfs.exists(p):
                        w, h = Image.open(io.BytesIO(catalog.vfs.read(p))).size
                        return h / max(w, 1)
                except Exception:
                    continue
    return None


def decal_texture_length(catalog, material, width, default):
    """
    DecalRoad textureLength (m along the road per texture repeat) that keeps a material's texture
    unstretched at a given width: its aspect times the width, as stock levels set it (a 1:4 edge
    texture at 2 m -> 8, a 1:16 dirt texture at 6 m -> 96). `default` without the asset library.
    """
    if catalog is None or not material:
        return default
    cache = catalog.__dict__.setdefault("_decal_aspect", {})
    key = str(material).lower()
    if key not in cache:
        try:
            cache[key] = _material_aspect(catalog, material)
        except Exception:
            cache[key] = None
    aspect = cache[key]
    return default if aspect is None else round(max(0.5, aspect * float(width)), 2)


def verge_sampler(ground_entities, heights_fn, size, steep=30.0):
    """
    fn(xz) -> bool per point: True where the ground beside a road is grass, False where it is bare
    (a Ground Cover layer whose preview colour isn't green - dry grass, dirt, forest floor, rock - or
    slopes steeper than `steep` degrees: cut and fill banks). Later Ground Cover nodes paint on top.
    """
    maps = []
    for ent in ground_entities or ():
        idx = getattr(ent, "index_map", None)
        if idx is None or not hasattr(ent, "layer_colors"):
            continue
        cols = np.asarray(ent.layer_colors(), np.float64).reshape(-1, 3)
        lut = np.zeros(256, np.int8)          # 0 unpainted, 1 grass, -1 bare
        if len(cols):
            green = cols[:, 1] - np.maximum(cols[:, 0], cols[:, 2]) > 0.04
            lut[:len(cols)] = np.where(green, 1, -1)
        maps.append((idx, lut))
    cos_steep = np.cos(np.radians(steep))

    def fn(xz):
        xz = np.asarray(xz, np.float64).reshape(-1, 2)
        kind = np.ones(len(xz), np.int8)
        for idx, lut in maps:
            m = idx.shape[0]
            cr = np.clip(np.rint((xz + size / 2.0) / size * (m - 1)).astype(np.intp), 0, m - 1)
            v = lut[idx[cr[:, 1], cr[:, 0]]]
            kind = np.where(v != 0, v, kind)
        grass = kind > 0
        if heights_fn is not None and len(xz):
            grass &= terrain_normals(heights_fn, xz, 1.5)[:, 2] > cos_steep
        return grass
    return fn


def _gap_mask(s, gaps, offset, width):
    """Samples kept by a decal at lateral `offset`, given marking_gaps entries for its road."""
    keep = np.ones(len(s), bool)
    offset = float(np.mean(offset))
    width = float(np.mean(width))
    for s0, s1, side in gaps:
        # side gaps take the lines on that side (a carriageway's right edge line sits only ~w/5 off its
        # centreline: its lane block is off-centre)
        if side == 0 or (abs(offset) > width / 8.0 and np.sign(offset) == side):
            keep &= ~((s >= s0) & (s <= s1))
    return keep


def _edge_runs(s, grass, window=30.0):
    """Majority-smoothed grass/bare kind along a road: [(first, last, is_grass)] runs (shared ends)."""
    from scipy import ndimage as sp_ndimage
    ds = max(float(np.median(np.diff(s))) if len(s) > 1 else 1.0, 1e-3)
    sm = sp_ndimage.uniform_filter1d(grass.astype(np.float64), max(1, int(round(window / ds))), mode="nearest")
    kind = sm >= 0.5
    out, start = [], 0
    for k in range(1, len(kind)):
        if kind[k] != kind[k - 1]:
            out.append((start, k, bool(kind[start])))
            start = k
    out.append((start, len(kind) - 1, bool(kind[start])))
    return out


def _bezier(p0, c, p1, n):
    t = np.linspace(0.0, 1.0, n)[:, None]
    return (1 - t) ** 2 * p0 + 2 * (1 - t) * t * c + t ** 2 * p1


def junction_dirt_paths(network, classes, length):
    """
    [(road index, direction, points (N, 2), width)]: where an unpaved road joins a paved one, the
    paths vehicles take turning onto it either way - from a few metres up the dirt road, through the
    mouth and into the near lane of the paved road for `length` m - for dirt tracked onto the asphalt.
    """
    from src.core.roads import nearest_on_polyline, road_params, resample_polyline
    out = []
    if length <= 0:
        return out
    for i, road in enumerate(network.roads):
        j = getattr(road, "join_road", None)
        if j is None or not (0 <= j < len(network.roads)) or len(road.points) < 3 \
                or getattr(road, "join_kind", "T") != "T":
            continue
        parent = network.roads[j]
        if road.cls not in classes or parent.cls not in classes or len(parent.points) < 2:
            continue
        cc, pc = road_params(road, classes), road_params(parent, classes)
        if not cc.unpaved or pc.unpaved:
            continue
        s, ps = _arclength(road.points), _arclength(parent.points)
        jp, param = nearest_on_polyline(parent.points, road.points[-1])
        k = int(np.clip(np.floor(param), 0, len(parent.points) - 2))
        s_join = ps[k] + (param - k) * (ps[k + 1] - ps[k])
        t = parent.points[k + 1] - parent.points[k]
        t = t / max(np.linalg.norm(t), 1e-9)
        nrm = np.array([-t[1], t[0]])
        back = road.points[int(np.searchsorted(s, max(s[-1] - 8.0, 0.0)))]
        app = jp - back
        app = app / max(np.linalg.norm(app), 1e-9)
        sin_a = max(abs(t[0] * app[1] - t[1] * app[0]), 0.4)
        s_edge = s[-1] - (pc.width / 2.0) / sin_a
        if s_edge <= 4.0:
            continue
        p_edge = np.array([np.interp(s_edge, s, road.points[:, 0]), np.interp(s_edge, s, road.points[:, 1])])
        lead = road.points[(s >= s_edge - 4.0) & (s < s_edge)]
        lead = np.vstack([lead, p_edge]) if len(lead) else p_edge[None]
        for d in (1, -1):
            s_end = float(np.clip(s_join + d * length, 0.0, ps[-1]))
            if abs(s_end - s_join) < 5.0:
                continue
            lane = nrm * (-d * pc.width / 4.0)          # right-hand traffic: the near lane
            q = np.array([np.interp(s_end, ps, parent.points[:, 0]), np.interp(s_end, ps, parent.points[:, 1])])
            # Parent samples from a few metres past the mouth to the end, so the tail follows the road
            sel = ((ps - s_join) * d > min(6.0, abs(s_end - s_join) / 2.0)) & ((ps - s_end) * d < 0)
            tail = parent.points[sel][::d] if sel.any() else np.zeros((0, 2))
            tail = np.vstack([tail, q]) + lane
            curve = _bezier(p_edge, jp + lane, tail[0], 12)[1:]
            pts = resample_polyline(np.vstack([lead, curve, tail[1:]]), 1.0)
            out.append((i, d, pts, float(min(cc.width * 0.8, pc.width / 2.0))))
    return out


# Dead ends (road ends that meet no other road): the surface and wear decals fade out over the last
# fan length and splay up to (1 + FAN_WIDEN) x wide there, like ground worn by vehicles turning round;
# the edge blends and lines fade out over it too. The terrain under them is painted with the road's
# material in a round cap (carving and paint project onto the end point), so the decal runs out on dirt.
FAN_WIDEN = 0.5


def fan_length(width):
    return max(10.0, 3.0 * float(width))


def free_ends(network, classes):
    """{road index: (start free, end free)}: ends that meet no other road (dead ends, map edges)."""
    from scipy.spatial import cKDTree
    from src.core.roads import road_params
    roads = [(i, r) for i, r in enumerate(network.roads)
             if r.heights is not None and len(r.points) >= 2 and r.cls in classes]
    if not roads:
        return {}
    pts = np.vstack([r.points for _, r in roads])
    owner = np.concatenate([np.full(len(r.points), i) for i, r in roads])
    half = np.concatenate([np.full(len(r.points), road_params(r, classes).width / 2.0) for _, r in roads])
    kd = cKDTree(pts)
    reach = float(half.max()) * 2.0 + 2.0
    out = {}
    for i, r in roads:
        hw = road_params(r, classes).width / 2.0
        if getattr(r, "kind", "road") == "ring":
            out[i] = (False, False)         # a closed loop
            continue
        free = []
        for end, q in ((0, r.points[0]), (1, r.points[-1])):
            if (end == 1 and getattr(r, "join_road", None) is not None) or \
                    (end == 0 and getattr(r, "start_join", None) is not None):
                free.append(False)
                continue
            near = np.asarray(kd.query_ball_point(q, reach), dtype=np.int64)
            near = near[owner[near] != i]
            d = np.linalg.norm(pts[near] - q, axis=1) if len(near) else np.zeros(0)
            free.append(not bool((d <= hw + half[near] + 1.5).any()))
        out[i] = tuple(free)
    return out


def _fan_nodes(points_xz, heights, size, width, tolerance, lift, fan_start, fan_end):
    """_line_nodes with extra nodes over the fan length at free ends and their widths splayed out."""
    pts = np.asarray(points_xz, dtype=np.float64)
    wmax = float(np.max(width))
    wtyp = float(np.median(width))      # a junction flare at the other end doesn't lengthen the fan
    at = decal_node_positions(pts, wmax, widths=width if np.ndim(width) else None)
    length = float(at[-1])
    fan = min(fan_length(wtyp), 0.4 * length)
    forced = []
    if fan_start:
        forced += [0.5 * fan, fan]
    if fan_end:
        forced += [length - fan, length - 0.5 * fan]
    at = _with_nodes_at(at, [f for f in forced if 0.0 < f < length], max(DECAL_MIN_SPACING, wtyp))
    nodes = _line_nodes(pts, heights, size, width, tolerance, lift=lift, at=at)
    for node, a in zip(nodes, at):
        k = 0.0
        if fan_start:
            k = max(k, 1.0 - a / fan)
        if fan_end:
            k = max(k, 1.0 - (length - a) / fan)
        if k > 0:
            node[3] = round(float(node[3]) * (1.0 + FAN_WIDEN * min(k, 1.0) ** 2), 3)
    return nodes, fan


def decal_roads(network, size, classes, group, options, markings=None, heights_fn=None, verge_fn=None):
    """
    DecalRoad objects (dicts) for a RoadNetwork, drawn top to bottom by renderPriority (lower on top):
    line markings, dirt tracked onto paved roads at unpaved junctions, the surfaces' wear overlays,
    edge blends (grass or bare-ground material by `verge_fn`, broken at junction mouths) and the road
    surfaces (A over B over C). Roads with bridges are split so only the pieces over the decks get
    `overObjects` (with it a decal projects onto every object below it - guardrails, poles, water,
    the bridge sides - and smears down them; on the ground it isn't needed).
    `heights_fn(xz)` (the exported terrain) puts decals away from the centreline on the ground.
    """
    from src.core.roads import road_params
    from src.core.road_carving import bridge_flags
    from src.core.road_mud import mud_flags
    from src.core.carriageways import drawing_network
    markings = markings or DEFAULT_MARKINGS
    cat = getattr(options, "catalog", None)
    out = _median_decals(network, size, classes, group, cat, options.node_tolerance)
    # Divided roads are drawn as their two one-way carriageways
    network, classes = drawing_network(network, classes)
    gaps = marking_gaps(network, classes)
    verge_gaps = ramp_verge_gaps(network)
    ends = free_ends(network, classes)
    tol = options.node_tolerance

    for i, road in enumerate(network.roads):
        if road.heights is None or len(road.points) < 2 or road.cls not in classes:
            continue
        p = road_params(road, classes)
        over = _over_flags(road)
        bridge = bridge_flags(road)
        lanes = int(road.lanes if getattr(road, "lanes", None) is not None else p.lanes)
        n = len(road.points)
        s = _arclength(road.points)
        base = f"{group}_{road.cls}_{getattr(road, 'name_key', i)}"
        preset = CLASS_DECAL.get(road.cls, CLASS_DECAL["A"])
        W = _road_widths(road, p)                    # float, or per sample (tapers, flares)

        def wsl(a, b, W=W):
            return W[a:b + 1] if np.ndim(W) else W
        tl = decal_texture_length(cat, p.decal_material, p.width, preset["textureLength"])
        ring = getattr(road, "kind", "road") == "ring"

        def split_ring(parts, ring=ring, n=n):
            """A closed ring is drawn in two overlapping halves (a DecalRoad isn't a loop)."""
            if not ring:
                return parts
            out_ = []
            for a, b, ob in parts:
                mid = n // 2
                if a < mid - 2 and b > mid + 2:
                    out_ += [(a, mid + 2, ob), (mid - 2, b, ob)]
                else:
                    out_.append((a, b, ob))
            return out_
        pieces = split_ring(_pieces(0, n - 1, over))
        free = ends.get(i, (False, False))
        fan = fan_length(p.width)
        if getattr(road, "one_way", False):
            nav_lanes = dict(oneWay=True, lanesLeft=0, lanesRight=max(lanes, 1))
        else:
            nav_lanes = dict(lanesLeft=lanes // 2, lanesRight=lanes - lanes // 2)

        def end_fades(a, b, length, free=free, fan=fan, n=n):
            """(fan at start, fan at end, startEndFade) of samples a..b: fans only at the road's dead ends."""
            fs, fe = free[0] and a == 0, free[1] and b == n - 1
            f = min(fan, 0.4 * length)
            return fs, fe, [round(f, 2) if fs else 0, round(f, 2) if fe else 0]

        # No surface Decal Material: the road shows the terrain painted under it (Terrain Material), e.g. dirt
        # tracks in a custom ground texture; without AI roads an invisible decal still carries the navigation
        surface = p.decal_material or ("" if getattr(options, "ai_roads", False) else AI_MATERIAL)
        for m, (a, b, on_bridge) in enumerate(pieces if surface else ()):
            fs, fe, fade = end_fades(a, b, s[b] - s[a])
            if fs or fe:
                nodes, _ = _fan_nodes(road.points[a:b + 1], road.heights[a:b + 1], size, wsl(a, b), tol, 0.02, fs, fe)
            else:
                nodes = _line_nodes(road.points[a:b + 1], road.heights[a:b + 1], size, wsl(a, b), tol)
            nav = (dict(drivability=-1) if getattr(options, "ai_roads", False) else
                   dict(drivability=preset["drivability"], **nav_lanes))
            obj = _decal(base + (f"_{m}" if len(pieces) > 1 else ""), group, surface, nodes,
                         preset["renderPriority"], tl, **nav)
            if fs or fe:
                obj["startEndFade"] = fade      # dead end: fades out on the road-coloured ground
            if on_bridge:
                obj["overObjects"] = True  # also project onto the bridge deck (MeshRoad)
            out.append(obj)

        own_gaps = gaps.get(i, ())
        # Wear overlay: stops at the parent's edge where this road joins another
        if getattr(p, "overlay_material", ""):
            keep = _gap_mask(s, [g for g in own_gaps if g[2] == 0], 0.0, p.width)
            muddy = mud_flags(road, 0.05)
            if muddy is not None:
                keep &= ~muddy      # dry tyre tracks don't cross the mud
            parts = split_ring([pc for a, b in _runs_of(keep) if b > a for pc in _pieces(a, b, over)])
            otl = decal_texture_length(cat, p.overlay_material, p.width, 40)
            for m, (a, b, on_bridge) in enumerate(parts):
                fs, fe, fade = end_fades(a, b, s[b] - s[a])
                if fs or fe:
                    nodes, _ = _fan_nodes(road.points[a:b + 1], road.heights[a:b + 1], size, wsl(a, b), tol, 0.022,
                                          fs, fe)
                else:
                    nodes = _line_nodes(road.points[a:b + 1], road.heights[a:b + 1], size, wsl(a, b), tol, lift=0.022)
                obj = _decal(f"{base}_wear" + (f"_{m}" if len(parts) > 1 else ""), group, p.overlay_material,
                             nodes, DECAL_PRIORITY["overlay"], otl, drivability=-1)
                if fs or fe:
                    obj["startEndFade"] = fade
                if on_bridge:
                    obj["overObjects"] = True
                out.append(obj)

        # Edge blends just outside the surface edges, off bridges, broken at junction mouths
        if getattr(p, "grass_edge_material", "") or getattr(p, "dirt_edge_material", ""):
            ew = float(getattr(p, "edge_width", 2.0))
            k = 0
            for side in getattr(road, "edge_sides", (1, -1)):
                off = side * (np.asarray(W) / 2.0 + EDGE_DECAL_OUTSET * ew)
                pts = offset_polyline(road.points, off)
                keep = _gap_mask(s, list(own_gaps) + verge_gaps.get(i, []), off, p.width)
                if bridge is not None:
                    keep &= ~bridge
                outside = offset_polyline(road.points, side * (np.asarray(W) / 2.0 + p.shoulder + 6.0))
                grass = verge_fn(outside) if verge_fn is not None else np.ones(n, bool)
                for a, b, _o in split_ring([(a, b, False) for a, b in _runs_of(keep)]):
                    if s[b] - s[a] < 3.0:
                        continue
                    for ra, rb, is_grass in _edge_runs(s[a:b + 1], grass[a:b + 1]):
                        ra, rb = a + ra, a + rb
                        mat = p.grass_edge_material if is_grass else p.dirt_edge_material
                        if not mat or rb <= ra:
                            continue
                        z = (np.asarray(heights_fn(pts[ra:rb + 1]), np.float64) if heights_fn is not None
                             else road.heights[ra:rb + 1])
                        nodes = _line_nodes(pts[ra:rb + 1], z, size, ew, tol, lift=0.03)
                        efade = end_fades(ra, rb, s[rb] - s[ra])[2]
                        efade = [max(1, efade[0]), max(1, efade[1])]
                        if side < 0:
                            # Edge textures are one-sided: opaque with a hard edge at u = 1, fading
                            # out towards u = 0, and BeamNG lays u = 0 on the left of travel. Stock
                            # levels run every edge decal with the road on its right, so the hard
                            # edge meets the asphalt and the fade runs out over the verge.
                            nodes = nodes[::-1]
                            efade = efade[::-1]
                        out.append(_decal(f"{base}_edge{'L' if side > 0 else 'R'}{k}", group, mat, nodes,
                                          DECAL_PRIORITY["edge"], decal_texture_length(cat, mat, ew, 8),
                                          drivability=-1, startEndFade=efade))
                        k += 1

        out += _mud_decals(road, getattr(road, "name_key", i), p, size, group, cat, heights_fn, tol)

        if not options.markings:
            continue
        out += _gore_decal(road, p, size, group, markings.get("gore", ""), cat, tol, heights_fn,
                           float(markings.get("width", 0.15)))
        out += _give_way_line(network, classes, i, road, p, size, group, markings, heights_fn)
        for k, (material, offset, only) in enumerate(_markings(road, p, markings)):
            if not material:
                continue
            pts = offset_polyline(road.points, offset)
            keep = _gap_mask(s, own_gaps, offset, p.width)
            if only is not None:
                keep &= only
            runs = [r for r in _runs_of(keep) if r[1] - r[0] >= 1]
            parts = split_ring([pc for a, b in runs for pc in _pieces(a, b, over)])
            for m, (a, b, on_bridge) in enumerate(parts):
                nodes = _line_nodes(pts[a:b + 1], road.heights[a:b + 1], size,
                                    float(markings.get("width", 0.15)), tol, lift=0.025)
                line = _decal(f"{base}_line{k}" + (f"_{m}" if len(parts) > 1 else ""), group, material, nodes,
                              DECAL_PRIORITY["line"], 6, drivability=-1)
                lfade = end_fades(a, b, s[b] - s[a])[2]
                if any(lfade):
                    line["startEndFade"] = lfade
                if on_bridge:
                    line["overObjects"] = True
                out.append(line)

    # Dirt tracked onto paved roads where unpaved roads join them
    dirt = markings.get("junction_dirt", "")
    length = float(markings.get("junction_dirt_length", 25.0))
    if dirt:
        for i, d, pts, w in junction_dirt_paths(network, classes, length):
            road = network.roads[i]
            parent = network.roads[road.join_road]
            if heights_fn is not None:
                z = np.asarray(heights_fn(pts), np.float64)
            else:   # no terrain: the nearest centreline height of the two roads
                both = np.vstack([road.points, parent.points])
                hz = np.concatenate([road.heights, parent.heights])
                z = hz[np.argmin(((pts[:, None, :] - both[None]) ** 2).sum(-1), axis=1)]
            nodes = _line_nodes(pts, z, size, w, tol, lift=0.03)
            out.append(_decal(f"{group}_{road.cls}_{getattr(road, 'name_key', i)}_junction_dirt{'a' if d > 0 else 'b'}", group, dirt, nodes,
                              DECAL_PRIORITY["junction"], decal_texture_length(cat, dirt, w, 8), drivability=-1,
                              startEndFade=[2, round(0.6 * length, 1)]))
    return out


def _give_way_line(network, classes, i, road, p, size, group, markings, heights_fn):
    """A line across the approach lane(s) where a marked, paved road meets another at a T (or enters a
    roundabout): Road Architect's end stop line (m_line_white). Two-way roads: from the centre to the
    right edge; one-way ones: across."""
    material = markings.get("give_way", "")
    if not material or getattr(p, "unpaved", False):
        return []
    marked = getattr(p, "edge_lines", False) or getattr(p, "centre_line", "None") != "None" or         getattr(road, "kind", "road") == "ramp"
    if not marked:
        return []
    out = []
    s = _arclength(road.points)
    widths = np.asarray(_road_widths(road, p), np.float64) * np.ones(len(s))
    for end in ("end", "start"):
        if end == "start" and getattr(road, "one_way", False):
            continue                    # one-way roads only leave from their start
        mouth = t_mouth(network, classes, i, end)
        if mouth is None:
            continue
        _j, _s_join, _side, trim, _half = mouth
        s_line = float(s[-1]) - trim - 0.5 if end == "end" else trim + 0.5
        if s_line < 2.0 or s_line > s[-1] - 2.0:
            continue
        q = np.array([np.interp(s_line, s, road.points[:, 0]), np.interp(s_line, s, road.points[:, 1])])
        k = int(np.clip(np.searchsorted(s, s_line), 1, len(s) - 1))
        t = road.points[k] - road.points[k - 1]
        t = t / max(np.linalg.norm(t), 1e-9)
        n = np.array([-t[1], t[0]])
        # across the lane only, not the flared corners around it
        e = min(float(np.interp(s_line, s, widths)), float(p.width)) / 2.0 - 0.3
        # Traffic heading into the junction: at the end it keeps right of the road's direction (-n), at
        # the start it travels against it (+n)
        lo, hi = (-e, e) if getattr(road, "one_way", False) else ((-e, -0.15) if end == "end" else (0.15, e))
        pts = np.vstack([q + n * lo, q + n * (0.5 * (lo + hi)), q + n * hi])
        z = (np.asarray(heights_fn(pts), np.float64) if heights_fn is not None
             else np.full(3, float(np.interp(s_line, s, road.heights))))
        lw = float(markings.get("give_way_width", 0.3))
        nodes = _line_nodes(pts, z, size, lw, lift=0.025, at=_arclength(pts))
        name = f"{group}_{road.cls}_{getattr(road, 'name_key', i)}_giveway" + ("" if end == "end" else "S")
        out.append(_decal(name, group, material, nodes, DECAL_PRIORITY["line"], 6, drivability=-1))
    return out


GORE_CHEVRON_SPACING = 6.0     # m between the chevrons in a ramp's gore
GORE_CHEVRON_WIDTH = 0.35      # m: the chevron bars
GORE_MIN_GAP = 1.2             # m: no chevrons where the gore is narrower


def _gore_decal(road, p, size, group, material, cat, tol, heights_fn=None, line_width=0.15):
    """
    Chevrons in a ramp's gore: the wedge between its lane and the carriageway it leaves or joins, from
    where they part to the nose, bounded by the ramp's solid edge line and the carriageway's own edge
    line. Each chevron is a V of two short bars (one DecalRoad each) pointing upstream, laid at 45 deg
    between the two lines, every GORE_CHEVRON_SPACING m where the wedge is at least GORE_MIN_GAP wide.
    (One DecalRoad of the hatch texture over the whole wedge, its width growing from nothing, squeezed
    and skewed the hatching.)
    """
    if not material or getattr(road, "kind", "road") != "ramp" or "gore" not in road.meta:
        return []
    g0, g1 = road.meta["gore"]
    s = _arclength(road.points)
    if g1 - g0 < 2.0:
        return []
    gap_max = float(road.meta.get("gore_gap", 3.0))
    off = road.meta.get("direction") == "off"
    w_all = np.asarray(_road_widths(road, p), np.float64)
    w_all = np.broadcast_to(w_all, (len(s),)) if np.ndim(w_all) else np.full(len(s), float(w_all))
    t = np.gradient(np.asarray(road.points, np.float64), axis=0)
    t /= np.maximum(np.linalg.norm(t, axis=1, keepdims=True), 1e-12)
    normal = np.column_stack([-t[:, 1], t[:, 0]])          # left of travel: the carriageway's side

    def frame(x):
        q = np.array([np.interp(x, s, road.points[:, 0]), np.interp(x, s, road.points[:, 1])])
        nn = np.array([np.interp(x, s, normal[:, 0]), np.interp(x, s, normal[:, 1])])
        tt = np.array([np.interp(x, s, t[:, 0]), np.interp(x, s, t[:, 1])])
        return q, tt / max(np.linalg.norm(tt), 1e-9), nn / max(np.linalg.norm(nn), 1e-9)

    def gap_at(x):
        u = np.clip((x - g0) / (g1 - g0), 0.0, 1.0)
        u = u if off else 1.0 - u
        return gap_max * u * u * (3.0 - 2.0 * u)

    out = []
    name = f"{group}_{road.cls}_{getattr(road, 'name_key', '')}_gore"
    k = 0
    for x in np.arange(g0 + GORE_CHEVRON_SPACING / 2.0, g1, GORE_CHEVRON_SPACING):
        gap = gap_at(x)
        if gap < GORE_MIN_GAP:
            continue
        w = float(np.interp(x, s, w_all))
        # between the inner edges of the two lines: the ramp's line lies 0.25 m inside its surface edge,
        # the carriageway's 0.25 m inside the other side of the gap
        lo = w / 2.0 - 0.25 + line_width / 2.0 + 0.1
        hi = w / 2.0 + gap + 0.25 - line_width / 2.0 - 0.1
        if hi - lo < 0.5:
            continue
        mid = 0.5 * (lo + hi)
        reach = 0.5 * (hi - lo)                           # 45 deg: as far along as across
        q, tt, nn = frame(x)
        apex = q + nn * mid
        for side, lat in ((0, lo), (1, hi)):
            end = q + nn * lat + tt * reach               # arms run downstream from the apex
            pts = np.vstack([apex, 0.5 * (apex + end), end])
            z = (np.asarray(heights_fn(pts), np.float64) if heights_fn is not None
                 else np.full(3, float(np.interp(x, s, road.heights))))
            nodes = _line_nodes(pts, z, size, GORE_CHEVRON_WIDTH, lift=0.025, at=_arclength(pts))
            out.append(_decal(f"{name}{k}{'ab'[side]}", group, material, nodes, DECAL_PRIORITY["line"],
                              decal_texture_length(cat, material, GORE_CHEVRON_WIDTH, 6), drivability=-1))
        k += 1
    return out


MEDIAN_OVERLAP = 0.3     # m a median decal reaches under the carriageways' surface decals (both sides)


def _median_decals(network, size, classes, group, cat, tol):
    """Median Material decals down the middle of divided roads, as wide as the median (it narrows to
    nothing where the road continues as an undivided one)."""
    from src.core.roads import road_params, road_widths
    from src.core.carriageways import carriageway_layout
    out = []
    for i, road in enumerate(network.roads):
        p = classes.get(road.cls)
        if p is None or not getattr(p, "divided", False) or not p.median_material or road.heights is None \
                or len(road.points) < 2:
            continue
        p = road_params(road, classes)
        median = carriageway_layout(p, road_widths(road, classes))[0]
        over = _over_flags(road)
        tl = decal_texture_length(cat, p.median_material, p.median_width, 8)
        m = 0
        for a0, b0 in _runs_of(median > 0.3):
            if b0 - a0 < 2:
                continue
            # pieces over bridge decks project onto them (overObjects), like the surfaces
            for a, b, on_bridge in _pieces(a0, b0, over):
                width = median[a:b + 1] + MEDIAN_OVERLAP   # tucked under the carriageways' edges: no seam
                nodes = _line_nodes(road.points[a:b + 1], road.heights[a:b + 1], size, width, tol, lift=0.025)
                obj = _decal(f"{group}_{road.cls}_{i}_median{m}", group, p.median_material, nodes,
                             DECAL_PRIORITY["median"], tl, drivability=-1)
                if on_bridge:
                    obj["overObjects"] = True
                out.append(obj)
                m += 1
    return out


def _mud_decals(road, i, p, size, group, cat, heights_fn, tol):
    """
    DecalRoads of a road's mud sections: a mud surface over the surface and shoulders, rut furrows on
    it (both fading in over the section's ramps, so the trail runs into the mud) and muddy water in
    the holes of the ruts, plus the class's scattered mud puddles along the rest of the road
    (src/core/road_mud.py). On the terrain (`heights_fn`) when given: the ruts lie below the profile.
    """
    from src.core.road_mud import RAMP, mud_puddles
    out = []
    spans = getattr(road, "mud", None) or []
    if not spans and getattr(p, "mud_puddles_per_km", 0.0) <= 0:
        return out
    s = _arclength(road.points)
    base = f"{group}_{road.cls}_{i}"

    def ground(pts, fallback):
        return np.asarray(heights_fn(pts), np.float64) if heights_fn is not None else fallback

    for k, (a, b) in enumerate(spans):
        pts = road.points[a:b + 1]
        if len(pts) < 2:
            continue
        ramp = round(min(RAMP, 0.3 * float(s[b] - s[a])), 2)
        layers = ((p.mud_material, p.width + 2.0 * p.shoulder + 1.0, DECAL_PRIORITY["mud"], 0.03, 0.0),
                  (p.rut_material, min(p.width, 2.8), DECAL_PRIORITY["ruts"], 0.035, ramp * 0.5))
        for name, (material, width, prio, lift, extra) in zip(("mud", "ruts"), layers):
            if not material:
                continue
            nodes = _line_nodes(pts, ground(pts, road.heights[a:b + 1]), size, width, tol, lift=lift)
            out.append(_decal(f"{base}_{name}{k}", group, material, nodes, prio,
                              decal_texture_length(cat, material, width, 4.0 * width), drivability=-1,
                              startEndFade=[ramp + extra, ramp + extra]))
    def strip(name, material, s0, s1, off, wd, prio, lift, fade):
        # A decal along the road from s0 to s1, `off` to the side, textured once across
        if s0 < 0 or s1 > s[-1] or s1 - s0 < 1.0:
            return
        at = np.linspace(s0, s1, max(3, int(np.ceil((s1 - s0) / 3.0)) + 1))
        centre = np.column_stack([np.interp(at, s, road.points[:, 0]), np.interp(at, s, road.points[:, 1])])
        pts = offset_polyline(centre, off)
        z = ground(pts, np.interp(at, s, road.heights))
        sub = _arclength(pts)
        nodes = _line_nodes(pts, z, size, wd, at=decal_node_positions(pts, wd) if s1 - s0 > 8.0 else sub,
                            lift=lift)
        fade = round(min(fade, 0.45 * (s1 - s0)), 2)
        out.append(_decal(name, group, material, nodes, prio, decal_texture_length(cat, material, wd, wd),
                          drivability=-1, startEndFade=[fade, fade]))

    for k, (s0, s1, off, wd, kind) in enumerate(mud_puddles(road, p, 0, p.mud_puddles_per_km)):
        if kind == "patch":
            # a small mud hole on the dry trail, water in its middle
            if p.mud_material:
                strip(f"{base}_mudpatch{k}", p.mud_material, s0, s1, off, wd, DECAL_PRIORITY["mud"], 0.03,
                      0.4 * (s1 - s0))
            sc, half = 0.5 * (s0 + s1), 0.3 * (s1 - s0)
            s0, s1, wd = sc - half, sc + half, 0.55 * wd
        if p.mud_puddle_material:
            strip(f"{base}_mudwater{k}", p.mud_puddle_material, s0, s1, off, wd, DECAL_PRIORITY["mud_water"],
                  0.04, 1.5 if kind == "rut" else 0.4 * (s1 - s0))
    return out


def _arclength(points):
    pts = np.asarray(points, dtype=np.float64)
    return np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(pts, axis=0), axis=1))])


def _runs_of(flags):
    """[(first, last)] index ranges of consecutive True values."""
    f = np.concatenate([[False], np.asarray(flags, bool), [False]])
    d = np.diff(f.astype(np.int8))
    return list(zip(np.flatnonzero(d == 1), np.flatnonzero(d == -1) - 1))


AI_MATERIAL = "road_invisible"      # common content (art/shapes/common/decalroads), like stock AI roads


def _with_nodes_at(at, forced, spacing):
    """Node arc lengths `at` with the `forced` ones added; regular nodes closer than half the spacing
    to a forced one are dropped (the ends always stay)."""
    if not forced:
        return at
    forced = np.asarray(sorted(forced), dtype=np.float64)
    keep = [a for k, a in enumerate(at) if k in (0, len(at) - 1)
            or np.min(np.abs(forced - a)) >= spacing / 2.0]
    return np.unique(np.concatenate([keep, forced]))


def ai_roads(network, size, classes, group, options, key=""):
    """
    The road network for BeamNG's AI and traffic: one invisible (`road_invisible`) DecalRoad per road
    with drivability, lanes and speed limit, like the AI road groups of stock levels, while the visible
    surfaces carry no navigation data (drivability -1).

    Separate from the visible decals so each road stays one piece (the surfaces are split at bridges)
    and junctions connect exactly: a road that joins another (`join_road`) gets its end extended to
    the parent's centreline, and the parent gets a node at that point, so the navgraph builder finds
    the two meeting at a shared node instead of a road ending at the parent's edge.
    """
    from src.core.roads import road_params, nearest_on_polyline, value_at_param
    from src.core.carriageways import drawing_network
    # Divided roads: one one-way AI road along the lanes of each carriageway
    network, classes = drawing_network(network, classes)
    roads = network.roads
    base = {}
    for i, road in enumerate(roads):
        if road.heights is None or len(road.points) < 2 or road.cls not in classes:
            continue
        pts = np.asarray(road.points, np.float64)
        w = _road_widths(road, road_params(road, classes))
        off = getattr(road, "ai_offset", None)
        if off is not None:
            pts = offset_polyline(pts, off)
            w = _scalar(getattr(road, "ai_width", w))
        base[i] = (pts, np.asarray(road.heights, np.float64), w)

    def attach(i, j, q):
        """Point and height on road j's AI line nearest q; records the node j needs there."""
        ppts, ph, _w = base[j]
        jp, param = nearest_on_polyline(ppts, q)
        ps = _arclength(ppts)
        k = int(np.clip(np.floor(param), 0, len(ps) - 2))
        junctions.setdefault(j, []).append(ps[k] + (param - k) * (ps[k + 1] - ps[k]))
        return jp, value_at_param(ph, param)

    tails, junctions = {}, {}
    for i, (pts, h, w) in base.items():
        road = roads[i]
        j = getattr(road, "join_road", None)
        if j is not None and j in base and j != i:
            jp, jh = attach(i, j, pts[-1])
            if np.linalg.norm(jp - pts[-1]) > 0.05:
                pts, h = np.vstack([pts, jp]), np.append(h, jh)
                w = np.append(w, w[-1]) if np.ndim(w) else w
        j = getattr(road, "start_join", None)
        if j is not None and j in base and j != i:
            jp, jh = attach(i, j, pts[0])
            if np.linalg.norm(jp - pts[0]) > 0.05:
                pts, h = np.vstack([jp, pts]), np.concatenate([[jh], h])
                w = np.concatenate([[w[0]], w]) if np.ndim(w) else w
        tails[i] = (pts, h, w)

    out = []
    for i, (pts, h, w) in tails.items():
        road = roads[i]
        p = road_params(road, classes)
        preset = CLASS_DECAL.get(road.cls, CLASS_DECAL["A"])
        wmax = float(np.max(w))
        at = decal_node_positions(pts, wmax, widths=w if np.ndim(w) else None)
        at = _with_nodes_at(at, junctions.get(i, ()), max(DECAL_MIN_SPACING, float(np.median(w))))
        nodes = _line_nodes(pts, h, size, w, at=at, lift=0.05)
        if road.kind == "ring" and len(nodes) > 2 and nodes[-1][:3] != nodes[0][:3]:
            nodes.append(list(nodes[0]))        # closed loop: back to the first node
        extra = {"drivability": preset["drivability"]}
        lanes = int(road.lanes if getattr(road, "lanes", None) is not None else p.lanes)
        if getattr(road, "one_way", False):
            extra.update(oneWay=True, lanesLeft=0, lanesRight=max(lanes, 1))
        elif lanes >= 2:
            extra.update(lanesLeft=lanes // 2, lanesRight=lanes - lanes // 2)
        if getattr(p, "speed_limit", 0) > 0:
            extra["speedLimit"] = round(float(p.speed_limit) / 3.6, 3)     # m/s
        if road.bridges:
            extra["overObjects"] = True
        out.append(_decal(f"{group}_ai{key}_{road.cls}_{getattr(road, 'name_key', i)}", group, AI_MATERIAL,
                          nodes, None, 10, **extra))
        del out[-1]["renderPriority"]
    return out


def t_mouth(network, classes, i, end="end"):
    """Road i's T-junction mouth at its `end` ("end" or "start"), or None: (parent index, arc length on
    the parent, side of the parent it comes from (+1 left / -1 right of the parent's travel), length of
    the road's own end inside the parent's surface (lines stop there), half the mouth's length along the
    parent (its corners included))."""
    from src.core.roads import nearest_on_polyline, road_params
    road = network.roads[i]
    if end == "end":
        j, kind, rpts, fl = road.join_road, road.join_kind, road.points, getattr(road, "flare_end", 0.0)
    else:
        j, kind = getattr(road, "start_join", None), getattr(road, "start_kind", "T")
        rpts, fl = road.points[::-1], getattr(road, "flare_start", 0.0)
    if j is None or not (0 <= j < len(network.roads)) or len(road.points) < 3 or kind != "T":
        return None         # a road carrying on from another's end (a transition) keeps its lines
    parent = network.roads[j]
    if road.cls not in classes or parent.cls not in classes or len(parent.points) < 2:
        return None
    if getattr(parent, "kind", "road") == "carriageway":
        return None         # ramps leave and merge into a carriageway's lane: no T mouth, no give-way
    pc, cc = road_params(parent, classes), road_params(road, classes)
    s = _arclength(rpts)
    ps = _arclength(parent.points)
    jp, param = nearest_on_polyline(parent.points, rpts[-1])
    k = int(np.clip(np.floor(param), 0, len(parent.points) - 2))
    s_join = ps[k] + (param - k) * (ps[k + 1] - ps[k])
    t = parent.points[k + 1] - parent.points[k]
    t = t / max(np.linalg.norm(t), 1e-9)
    # Approach direction: from a point a few metres back on the joining road to the junction
    back = rpts[int(np.searchsorted(s, max(s[-1] - 8.0, 0.0)))]
    app = jp - back
    app = app / max(np.linalg.norm(app), 1e-9)
    sin_a = max(abs(t[0] * app[1] - t[1] * app[0]), 0.4)
    edge = pc.width / 2.0 + (0.0 if getattr(parent, "kind", "road") == "ring" else pc.shoulder)
    trim = (edge + 0.5) / sin_a
    side = 1 if (t[0] * (back - jp)[1] - t[1] * (back - jp)[0]) > 0 else -1
    flare = float(fl[0]) if isinstance(fl, (tuple, list)) else 0.0
    half = (cc.width / 2.0 + cc.shoulder + 3.0 + flare) / sin_a
    return j, s_join, side, trim, half


RAMP_VERGE_PAST_GORE = 30.0   # m along the ramp's curve beyond the gore without verge decals between them


def ramp_verge_gaps(network):
    """{road index: [(s0, s1, side)]}: where edge blends (grass/dirt verge decals) stop beside ramps.
    The carriageway's outer verge and the ramp's inner one (facing the carriageway, on its left) would
    otherwise lie across the ramp's taper, its lane, the gore and the start of its curve."""
    from src.core.roads import nearest_on_polyline
    gaps = {}
    for i, road in enumerate(network.roads):
        if getattr(road, "kind", "road") != "ramp" or len(road.points) < 2:
            continue
        spans = [road.meta.get(k) for k in ("alongside", "gore", "taper") if road.meta.get(k) is not None]
        if not spans:
            continue
        s = _arclength(road.points)
        lo, hi = min(a for a, _b in spans), max(b for _a, b in spans)
        on_ramp = road.join_road is not None and 0 <= road.join_road < len(network.roads) and             getattr(network.roads[road.join_road], "kind", "road") == "carriageway"
        if on_ramp:
            lo -= RAMP_VERGE_PAST_GORE
        else:
            hi += RAMP_VERGE_PAST_GORE
        lo, hi = max(lo, -1.0), min(hi, float(s[-1]) + 1.0)
        gaps.setdefault(i, []).append((lo, hi, 1))
        for j in (road.start_join, road.join_road):
            if j is None or not (0 <= j < len(network.roads)) or                     getattr(network.roads[j], "kind", "road") != "carriageway":
                continue
            parent = network.roads[j]
            ps = _arclength(parent.points)
            at = []
            for x in (max(lo, 0.0), min(hi, float(s[-1]))):
                q = np.array([np.interp(x, s, road.points[:, 0]), np.interp(x, s, road.points[:, 1])])
                _jp, param = nearest_on_polyline(parent.points, q)
                k = int(np.clip(np.floor(param), 0, len(ps) - 2))
                at.append(ps[k] + (param - k) * (ps[k + 1] - ps[k]))
            gaps.setdefault(j, []).append((min(at) - 5.0, max(at) + 5.0, -1))
    return gaps


def marking_gaps(network, classes):
    """
    {road index: [(s0, s1, side)]}: arclength ranges where line markings stop at junctions.
    A road that joins another stops all its lines at the parent's edge (side 0); the parent's
    edge line on the side the road comes from (+1 left / -1 right of travel) breaks across its mouth.
    """
    from src.core.roads import nearest_on_polyline, road_params
    gaps = {}
    for i, road in enumerate(network.roads):
        if getattr(road, "kind", "road") == "ramp" and len(road.points) >= 2:
            # The carriageway's edge line stops beside the ramp's lane (taper and alongside): the ramp's
            # dashed line separates them there. Along the gore it carries on and bounds the chevrons.
            a0, a1 = road.meta.get("alongside", (0.0, 0.0))
            g0, g1 = a0, a1
            s = _arclength(road.points)
            for end, j in (("start", road.start_join), ("end", road.join_road)):
                if j is None or not (0 <= j < len(network.roads)):
                    continue
                parent = network.roads[j]
                if getattr(parent, "kind", "road") != "carriageway":
                    continue
                lo, hi = min(a0, g0), max(a1, g1)
                q = [np.array([np.interp(x, s, road.points[:, 0]), np.interp(x, s, road.points[:, 1])])
                     for x in (lo, hi)]
                ps = _arclength(parent.points)
                at = []
                for x in q:
                    _jp, param = nearest_on_polyline(parent.points, x)
                    k = int(np.clip(np.floor(param), 0, len(ps) - 2))
                    at.append(ps[k] + (param - k) * (ps[k + 1] - ps[k]))
                gaps.setdefault(j, []).append((min(at), max(at), -1))
        # T mouths (t_mouth skips a ramp's carriageway end): an on-ramp's start on the crossing road
        # too, or its lines and verges ran across that road
        for end in ("end", "start"):
            mouth = t_mouth(network, classes, i, end)
            if mouth is None:
                continue
            j, s_join, side, trim, half = mouth
            if end == "end":
                s_end = float(_arclength(road.points)[-1])
                gaps.setdefault(i, []).append((s_end - trim, s_end + 1.0, 0))
            else:
                gaps.setdefault(i, []).append((-1.0, trim, 0))
            gaps.setdefault(j, []).append((s_join - half, s_join + half, side))
    return gaps


def groundcover_objects(ground_entities, options, group, level_name=None, painted=None):
    """
    GroundCover objects for the Grass presets of Ground Cover layers: each preset (a GroundCover of
    some level, looked up in options.catalog) is copied with every plant type moved onto the layer's
    terrain material, and its element budget scaled by the layer's Grass Density. Billboard materials
    are noted in options.grass_materials (material -> source level) so new levels can define them.
    `painted`: the terrain materials in the exported layer map; layers whose material isn't there
    (they painted nothing) get no GroundCover.
    """
    import copy
    import re
    presets = [(gi, ent, item) for gi, ent in enumerate(ground_entities) if hasattr(ent, "grass_presets")
               for item in ent.grass_presets() if painted is None or item[1] in painted]
    if not presets:
        return []
    for ent in ground_entities:
        for i in (ent.underwater_conflicts() if hasattr(ent, "underwater_conflicts") else ()):
            name = ent.layer_name(i) if hasattr(ent, "layer_name") else f"layer {i + 1}"
            options.warnings.append(
                f"{ent.name}: layer '{name}' has grass on {ent.get_property('Underwater Material')}, the "
                f"underwater bed's material, so it grows under water too. Give the bed another material.")
    cat = options.catalog
    if cat is None:
        options.warnings.append("Grass (GroundCover) needs the asset library: let the BeamNG asset scan "
                                "finish (Edit > Preferences sets the game folder), then export again.")
        return []
    out, missing, foreign = [], set(), set()
    for gi, ent, (layer, material, refs, density) in presets:
        for ref in refs:
            a = cat.find("groundcover", ref)
            obj = cat.definition(a) if a is not None else None
            if obj is None:
                missing.add(ref)
                continue
            o = copy.deepcopy(obj)
            types = []
            for t in o.get("Types") or []:
                if isinstance(t, dict) and (t.get("billboardUVs") or t.get("shapeFilename")):
                    t = dict(t, layer=material)
                types.append(t)
            o["Types"] = types
            safe = re.sub(r"[^A-Za-z0-9_]+", "_", a.name)
            o["name"] = f"{group}_grass_{gi}_L{layer + 1}_{safe}"
            o["persistentId"] = str(uuid.uuid4())
            o["__parent"] = group
            o.pop("position", None)
            if density != 1.0 and o.get("maxElements"):
                o["maxElements"] = max(1, int(round(float(o["maxElements"]) * density)))
            out.append(o)
            mat = o.get("material")
            if mat:
                options.grass_materials.setdefault(mat, a.level)
                m = cat.find("material", mat, a.level)
                if m is not None and m.level not in (None, (level_name or "").lower()) and                         (m.source is None or m.source.kind != "project"):
                    foreign.add(f"{mat} ({m.level})")
    if missing:
        options.warnings.append("Grass presets not found: " + ", ".join(sorted(missing)))
    if foreign and not options.texture_set:
        # Existing level: the billboard material must be defined in it (new levels copy definitions)
        options.warnings.append("Grass materials defined only in other levels (the grass stays invisible "
                                "unless this level defines them): " + ", ".join(sorted(foreign)))
    return out


def bridge_material(materials, part):
    """A deck material: the node's, or the common-content default when empty or an old default (the
    engine's DefaultRoadMaterial*, no longer defined in BeamNG 0.40: "NO MATERIAL"; road1_concrete /
    concrete_plain, translucent: see-through decks)."""
    from src.core.roads import BRIDGE_MATERIALS, LEGACY_BRIDGE_MATERIALS
    name = str(materials.get(part) or "").strip()
    if not name or name.lower() in LEGACY_BRIDGE_MATERIALS:
        return BRIDGE_MATERIALS[part]
    return name


def deck_widths(road, p):
    """Per-sample deck width: surface + shoulders, following the road's own width (a deck where a
    highway narrows into an A road kept the full width and the ground beside the narrower road stood
    above it)."""
    W = _road_widths(road, p)
    return (np.asarray(W, np.float64) if np.ndim(W) else np.full(len(road.points), float(W))) + 2.0 * p.shoulder


def bridge_meshroads(network, size, classes, group, bridge, materials, tolerance=0.25):
    """MeshRoad decks for the bridge spans of a RoadNetwork."""
    out = []
    for i, road in enumerate(network.roads):
        spans = getattr(road, "bridges", None) or []
        if not spans or road.heights is None:
            continue
        from src.core.roads import road_params
        W = deck_widths(road, road_params(road, classes))
        ds = road.length() / max(len(road.points) - 1, 1)
        over = max(1, int(np.ceil(1.5 / max(ds, 1e-6))))  # overlap the abutments slightly
        for k, (a, b) in enumerate(spans):
            a, b = max(0, a - over), min(len(road.points) - 1, b + over)
            # Top of the deck flush with the road surface (MeshRoad depth extends downwards)
            xyz, kept = simplify_polyline(to_beam_xyz(road.points[a:b + 1], road.heights[a:b + 1], size),
                                          tolerance, return_mask=True)
            if np.ptp(W[a:b + 1]) > 0.1:
                # keep the nodes where the width changes too
                kept |= np.r_[True, np.abs(np.diff(W[a:b + 1])) > 0.02]
                xyz = to_beam_xyz(road.points[a:b + 1], road.heights[a:b + 1], size)[kept]
            widths = W[a:b + 1][kept]
            nodes = [[round(float(x), 4), round(float(y), 4), round(float(z), 4), round(float(w), 3),
                      round(bridge.deck_depth, 3), 0, 0, 1] for (x, y, z), w in zip(xyz, widths)]
            out.append({
                "name": f"{group}_{road.cls}_{i}_bridge{k}",
                "class": "MeshRoad",
                "persistentId": str(uuid.uuid4()),
                "__parent": group,
                "position": nodes[0][:3],
                "topMaterial": bridge_material(materials, "top"),
                "bottomMaterial": bridge_material(materials, "bottom"),
                "sideMaterial": bridge_material(materials, "side"),
                "nodes": nodes,
            })
    return out


BRIDGE_DIR = ("art", "terrano", "bridges")


def bridge_support_meshes(road_entities, size, heights_fn):
    """[(name, origin (BeamNG x, y, z), {slot: (positions, normals, uvs, indices)} relative to the origin,
    {slot: material}, kind)] substructure of every bridge span of the Road Network nodes
    (src/core/bridge_structures.py). Names are unique across the nodes."""
    from src.core.bridge_structures import plan_network, mesh_solids
    nets = [(e.network, e.class_params()) for e in road_entities if getattr(e, "network", None) is not None]
    out = []
    for i, ent in enumerate(road_entities):
        net = getattr(ent, "network", None)
        if net is None or not net.roads or not hasattr(ent, "bridge_params"):
            continue
        bp = ent.bridge_params()
        if not bp.enabled or not bp.supports:
            continue
        classes = ent.class_params()
        mats = {k: bridge_material(ent.bridge_materials(), k) for k in ("side", "bottom")}
        key = f"{i}_" if len(road_entities) > 1 else ""
        for sup in plan_network(net, size, classes, bp, heights_fn, getattr(ent, "water_level", None),
                                [x for x in nets if x[0] is not net]):
            pts = np.vstack([s.corners for s in sup.solids])
            lo, hi = pts.min(axis=0), pts.max(axis=0)
            origin = np.array([(lo[0] + hi[0]) / 2 + size / 2.0, (lo[1] + hi[1]) / 2 + size / 2.0, hi[2]])
            origin = np.round(origin, 3)
            meshes = mesh_solids(sup.solids, size, origin)
            name = f"{GROUP_NAME}_{key}{net.roads[sup.road].cls}_{sup.road}_bridge{sup.span}_{sup.kind}"
            name = name.replace("+", "p")
            out.append((name, origin, meshes, {k: mats[k] for k in meshes}, sup.kind))
    return out


def bridge_support_dae(name, meshes, materials):
    """Collada bytes of one span's substructure: one detail level and a Colmesh of all its triangles."""
    from types import SimpleNamespace
    from src.trees.dae import dae_bytes
    from src.trees.mesh import MeshData
    parts = []
    for slot, (p, n, uv, idx) in meshes.items():
        parts.append(MeshData(slot, p, n, uv, np.ones((len(p), 4), np.float32), idx.astype(np.int32)))
    off, P, N, U, F = 0, [], [], [], []
    for m in parts:
        P.append(m.positions), N.append(m.normals), U.append(m.uvs), F.append(m.faces + off)
        off += len(m.positions)
    coll_slot = "side" if "side" in materials else next(iter(materials))
    coll = MeshData(coll_slot, np.vstack(P), np.vstack(N), np.vstack(U), np.ones((off, 4), np.float32),
                    np.vstack(F))
    model = SimpleNamespace(lods=[(2, parts)], billboard=None, collision=coll)
    return dae_bytes(model, name, materials, collision_material=coll_slot, tool="Terrano bridge supports")


def bridge_support_objects(road_entities, size, heights_fn, group, level_name):
    """(TSStatic dicts, {level-relative path: dae bytes}) for the bridge substructure."""
    objects, files = [], {}
    for name, origin, meshes, mats, _kind in bridge_support_meshes(road_entities, size, heights_fn):
        rel = "/".join(BRIDGE_DIR + (name + ".dae",))
        files[rel] = bridge_support_dae(name, meshes, mats)
        objects.append({"class": "TSStatic", "name": name, "persistentId": str(uuid.uuid4()), "__parent": group,
                        "position": [float(v) for v in origin], "rotationMatrix": [1, 0, 0, 0, 1, 0, 0, 0, 1],
                        "scale": [1, 1, 1], "shapeName": f"/levels/{level_name}/{rel}",
                        "collisionType": "Collision Mesh", "decalType": "Collision Mesh"})
    return objects, files


def write_bridge_supports(level_dir, files):
    """Write the support shapes (the folder is Terrano's: cleared first, so re-exporting is idempotent)."""
    import shutil
    folder = os.path.join(level_dir, *BRIDGE_DIR)
    if os.path.isdir(folder):
        shutil.rmtree(folder)
    written = []
    for rel, data in files.items():
        path = os.path.join(level_dir, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        written.append(path)
    return written


def terrain_layer_map(road_entities, n, base_material, ground_entities=(), road_masks=None, lot_paint=None,
                      size=None):
    """
    (layer map u8, material names). Pixels start as `base_material`; Ground Cover nodes paint
    their layers' materials (in tree order, later nodes on top); road surfaces go on top.
    `road_masks` (per road entity, from recarve_roads at resolution n) replaces the entities' own
    editor-resolution masks: resampling those from a coarse grid gives the road material sawtooth
    edges metres past the surface (5.9 m pixels on a 3 km, 512 map).
    `lot_paint`: [(material, world corners)] building pads (forecourts, yards), painted under the roads
    (needs the terrain `size`).
    """
    materials = [base_material]
    layers = np.zeros((n, n), dtype=np.uint8)
    for ent in ground_entities:
        idx = ent.index_map
        if idx is None:
            continue
        if idx.shape[0] != n:
            pos = np.rint(np.linspace(0, idx.shape[0] - 1, n)).astype(np.intp)
            idx = idx[np.ix_(pos, pos)]
        for i, layer in enumerate(ent.layer_params()):
            hit = idx == i
            if not layer.enabled or not hit.any():
                continue
            name = layer.material or base_material
            if name not in materials:
                materials.append(name)
            layers[hit] = materials.index(name)
    if lot_paint and size:
        from PIL import Image, ImageDraw
        sz = float(size)
        for name, corners in lot_paint:
            img = Image.new("L", (n, n), 0)
            ImageDraw.Draw(img).polygon([tuple(map(float, q)) for q in (np.asarray(corners) + sz / 2) / sz * (n - 1)],
                                        fill=255)
            hit = np.asarray(img) > 0
            if name not in materials:
                materials.append(name)
            layers[hit] = materials.index(name)
    for k, ent in enumerate(road_entities):
        classes = ent.class_params()
        own = road_masks[k] if road_masks is not None else ent.road_masks
        from src.core.roads import ROAD_CLASSES
        for cls in reversed(ROAD_CLASSES):  # the most important class painted last (wins)
            mask = (own or {}).get(cls)
            if mask is None or cls not in classes or not classes[cls].enabled:
                continue
            name = classes[cls].terrain_material or base_material
            if name not in materials:
                materials.append(name)
            m = mask
            if m.shape[0] != n:
                from src.core.exporter import resample_array
                m = resample_array(m.astype(np.float32), n)
            layers[_road_paint(m >= 128, classes[cls].shoulder, size, n)] = materials.index(name)
    # Mud sections over the road surfaces (their material sets the MUD ground model)
    if size:
        from src.core.road_mud import mud_paint
        for ent in road_entities:
            net = getattr(ent, "network", None)
            if net is None or not any(getattr(r, "mud", None) for r in net.roads):
                continue
            classes = ent.class_params()
            by_mat = {}
            for c, p in classes.items():
                if p.enabled and p.mud_share > 0:
                    by_mat.setdefault(p.mud_terrain_material or base_material, []).append(c)
            for name, cls_list in by_mat.items():
                hit = mud_paint(net, {c: classes[c] for c in cls_list}, size, n)
                if not hit.any():
                    continue
                if name not in materials:
                    materials.append(name)
                layers[hit] = materials.index(name)
    return layers, materials


def _road_paint(surface, shoulder, size, n):
    """
    Pixels that take a road's terrain material: the surface grown over the shoulder plus one terrain
    square. BeamNG's wheels collide with the terrain under the decal, and the material of a square
    sets the ground model, so painting only the surface (which ends near the edge line) put the
    outer wheels on grass or mud: dirt spray on asphalt. The edge decals cover the painted strip.
    """
    if not surface.any():
        return surface
    cell = float(size) / max(n - 1, 1) if size else None
    grow = 1.0 if cell is None else max(1.0, (float(shoulder) + cell) / cell)
    from scipy import ndimage
    r = int(np.ceil(grow))
    yy, xx = np.mgrid[-r:r + 1, -r:r + 1]
    return ndimage.binary_dilation(surface, structure=(xx * xx + yy * yy) <= grow * grow + 1e-6)


# ---------------------------------------------------------------------------
# Water
# ---------------------------------------------------------------------------

WATER_TEMPLATE = {
    # Core game textures, as used by stock levels and mods
    "baseColor": [45, 108, 171, 255],
    "cubemap": "DefaultSkyCubemap",
    "depthGradientTex": "core/art/water/depthcolor_ramp.png",
    "foamTex": "core/art/water/foam.dds",
    "rippleTex": "core/art/water/ripple.dds",
}
SWAMP_COLOR = [70, 78, 40, 255]
# Rivers flow through their animated ripples and foam: the textures scroll along the river (rippleDir /
# foamDir [0, 1] is downstream in the River's own UV space) at rippleSpeed. Without them the surface is
# still. Values from east_coast_usa's stock river (core textures only).
RIVER_TEMPLATE = {
    "baseColor": [104, 97, 87, 255],
    "depthGradientTex": "core/art/water/river_depthcolor_ramp_b.png",
    "foamTex": "core/art/water/waterfall_foam_d.dds",
    "rippleTex": "core/art/water/waterfall_foam_n.dds",
    "Ripples (texture animation)": [
        {"rippleDir": [0, 0.5], "rippleMagnitude": 0.7, "rippleSpeed": 0.1, "rippleTexScale": [8, 6]},
        {"rippleDir": [0, 1], "rippleMagnitude": 0.9, "rippleSpeed": 0.2, "rippleTexScale": [7, 5]},
        {"rippleDir": [0, 0.8], "rippleMagnitude": 0.7, "rippleSpeed": 0.7, "rippleTexScale": [6, 4]}],
    "Foam": [{"foamDir": [0, 1], "foamOpacity": 0.5, "foamSpeed": -0.1, "foamTexScale": [2, 2]},
             {"foamDir": [0, 1], "foamOpacity": 1, "foamSpeed": -0.1, "foamTexScale": [1, 1]}],
    "Waves (vertex undulation)": [
        {"waveDir": [0, 1], "waveMagnitude": 0.2, "waveSpeed": 3},
        {"waveDir": [0.707, 0.707], "waveMagnitude": 0.2, "waveSpeed": 5},
        {"waveDir": [0.5, 0.86], "waveMagnitude": 0.2, "waveSpeed": 5}],
    "overallRippleMagnitude": 20, "overallFoamOpacity": 4, "overallWaveMagnitude": 0,
    "foamMaxDepth": 1, "foamAmbientLerp": 1, "foamRippleInfluence": 0.1,
    "underwaterColor": [108, 95, 75, 240], "waterFogDensity": 1, "waterFogDensityOffset": 0.05,
    "wetDarkening": 0.7, "wetDepth": 1, "distortFullDepth": 5,
    "segmentLength": 1, "subdivideLength": 0.25,
}


def _hex_rgba(text):
    """'#rrggbb' -> [r, g, b, 255] (None when it isn't a colour)."""
    t = str(text or "").strip().lstrip("#")
    try:
        return [int(t[i:i + 2], 16) for i in (0, 2, 4)] + [255] if len(t) == 6 else None
    except ValueError:
        return None


def water_objects(water_entities, size, group, tolerance=0.25):
    """River, WaterBlock and WaterPlane objects for Water nodes. Returns (objects, sea levels)."""
    out, seas = [], []
    for e_i, ent in enumerate(water_entities):
        ws = ent.water
        lake_rgb = _hex_rgba(ent.get_property("Lake Color")) if "Lake Color" in ent.properties else None
        for i, r in enumerate(ws.rivers):
            if len(r.points) < 2:
                continue
            xyz, keep = simplify_polyline(to_beam_xyz(r.points, r.surface, size), tolerance, return_mask=True)
            w, d = r.width[keep], r.depth[keep]
            nodes = [[round(float(x), 4), round(float(y), 4), round(float(z), 4), round(float(wi), 3),
                      round(float(di), 3), 0, 0, 1] for (x, y, z), wi, di in zip(xyz, w, d)]
            out.append({"name": f"{group}_river_{e_i}_{i}", "class": "River", "persistentId": str(uuid.uuid4()),
                        "__parent": group, "position": nodes[0][:3], "nodes": nodes,
                        **WATER_TEMPLATE, **RIVER_TEMPLATE})
        for i, body in enumerate(ws.bodies):
            for k, (x0, z0, x1, z1, bottom) in enumerate(body.blocks):
                depth = max(float(body.level - bottom), 0.5)
                obj = {"name": f"{group}_{body.kind}_{e_i}_{i}_{k}", "class": "WaterBlock",
                       "persistentId": str(uuid.uuid4()), "__parent": group,
                       # x/y: box centre; z: the water surface (the box extends scale.z downwards)
                       "position": [round((x0 + x1) / 2.0 + size / 2.0, 4), round((z0 + z1) / 2.0 + size / 2.0, 4),
                                    round(float(body.level), 4)],
                       "scale": [round(x1 - x0, 4), round(z1 - z0, 4), round(depth, 4)],
                       "overallWaveMagnitude": 0, **WATER_TEMPLATE}
                if body.kind == "swamp":
                    obj["baseColor"] = SWAMP_COLOR
                elif lake_rgb is not None:
                    obj["baseColor"] = lake_rgb
                out.append(obj)
        if ws.sea_level is not None:
            seas.append(float(ws.sea_level))
    if seas:
        out.append({"name": f"{group}_sea", "class": "WaterPlane", "persistentId": str(uuid.uuid4()),
                    "__parent": group, "position": [0, 0, round(max(seas), 4)], "overallRippleMagnitude": 1,
                    **WATER_TEMPLATE})
    return out, seas


def river_mismatch_warnings(water_entities, heights_fn, road_entities=(), share=0.1):
    """
    Warnings for rivers the exported terrain no longer fits: compared with the terrain the Water node
    left (`WaterSet.carved`), nodes after it (detail noise, filters) raised the bed above the water
    surface (the river sinks under ground) or lowered the banks below it (its edges hang in the air).
    Ground within a road's earthworks (causeways, fills, carved after the water on purpose) is left out.
    """
    from scipy.spatial import cKDTree
    from src.core.foliage import bilinear_heights
    from src.core.roads import road_params
    road_pts, reach = [], []
    for e in road_entities:
        net = getattr(e, "network", None)
        if net is None or not net.roads:
            continue
        classes, works = e.class_params(), e.earthwork_params()
        for r in net.roads:
            if len(r.points) and r.cls in classes:
                p = road_params(r, classes)
                road_pts.append(r.points)
                reach.append(np.full(len(r.points), p.width / 2.0 + p.shoulder + works.max_width + 2.0))
    kd = cKDTree(np.vstack(road_pts)) if road_pts else None
    reach = np.concatenate(reach) if reach else None
    max_reach = float(reach.max()) if reach is not None else 0.0

    def off_road(pts):
        if kd is None:
            return np.ones(len(pts), bool)
        found = np.zeros(len(pts), bool)
        for k, near in enumerate(kd.query_ball_point(pts, max_reach)):
            if near:
                d = np.linalg.norm(kd.data[near] - pts[k], axis=1)
                found[k] = bool((d <= reach[near]).any())
        return ~found

    out = []
    for ent in water_entities:
        ws = getattr(ent, "water", None)
        ref = getattr(ws, "carved", None)
        if ref is None:
            continue
        size = float(ws.size)
        before = lambda xz: bilinear_heights(ref, xz, size)  # noqa: E731
        buried = floating = total = 0
        for r in ws.rivers or []:
            pts = np.asarray(r.points, np.float64)
            if len(pts) < 2:
                continue
            keep = off_road(pts)
            if not keep.any():
                continue
            pts, surf = pts[keep], np.asarray(r.surface, np.float64)[keep]
            t = np.gradient(np.asarray(r.points, np.float64), axis=0)[keep]
            t /= np.maximum(np.linalg.norm(t, axis=1, keepdims=True), 1e-12)
            nrm = np.column_stack([-t[:, 1], t[:, 0]])
            now, was = np.asarray(heights_fn(pts)), np.asarray(before(pts))
            buried += int(((now > surf + 0.1) & (now > was + 0.25)).sum())
            for side in (1.0, -1.0):
                bank = pts + side * nrm * (np.asarray(r.width, np.float64)[keep][:, None] / 2.0 + 1.0)
                now, was = np.asarray(heights_fn(bank)), np.asarray(before(bank))
                floating += int(((now < surf - 0.3) & (now < was - 0.25)).sum())
            total += len(pts)
        if total and (buried > share * total or floating > 2 * share * total):
            out.append(f"Water node '{ent.name}': nodes after it changed the terrain around its rivers (bed "
                       f"raised above the water on {100 * buried / total:.0f}% of their length, banks lowered "
                       f"below it on {50 * floating / total:.0f}%), so they sink under ground or float. Move "
                       "those nodes before the Water node, or keep them off the water with an inverted Mask "
                       "(Feature Type: Water).")
    return out


def _existing_objects(level_dir, own_group_dir, cls):
    found = []
    for root, _dirs, files in os.walk(os.path.join(level_dir, "main")):
        if os.path.normpath(root) == os.path.normpath(own_group_dir):
            continue
        if "items.level.json" in files:
            found += [o for o in _read_ndjson(os.path.join(root, "items.level.json")) if o.get("class") == cls]
    return found


# ---------------------------------------------------------------------------
# Roadside objects
# ---------------------------------------------------------------------------

def is_shape_path(obj):
    return "/" in obj or obj.lower().endswith((".dae", ".cdae"))


def shape_bounds(catalog, path, _cache={}):
    """((min x, y, z), (max x, y, z)) of a shape's highest LOD in model space, or None."""
    if catalog is None or not path:
        return None
    key = (id(catalog), str(path).lower())
    if key not in _cache:
        b = None
        try:
            from src.assets.collada import parse_collada
            sh = catalog.shape(path)
            if sh is not None:
                dae = sh.vpath if sh.vpath.lower().endswith(".dae") else sh.vpath.rsplit(".", 1)[0] + ".dae"
                lo, hi = parse_collada(catalog.vfs.read(dae)).bounds()
                if float(np.max(hi - lo)) > 0.01:
                    b = (tuple(float(v) for v in lo), tuple(float(v) for v in hi))
        except Exception:
            b = None
        _cache[key] = b
    return _cache[key]


def shape_extent_x(catalog, path, axis=0):
    """(min, max) of a shape along model axis `axis` (0 = x, 1 = y), or None."""
    b = shape_bounds(catalog, path)
    return (b[0][axis], b[1][axis]) if b is not None and b[1][axis] - b[0][axis] > 0.05 else None


def forest_item_height(catalog, name):
    """Model height (m) of a forest item's shape, or None."""
    if catalog is None:
        return None
    a = catalog.find("forest_item", name)
    shape = a.meta.get("shape") if a is not None else None
    b = shape_bounds(catalog, shape) if shape else None
    return (b[1][2] - b[0][2]) if b is not None else None


RAIL_OVERLAP = 1.01     # chained segments overlap by 1% so curves show no seams


def roadside_objects(roadside_entities, heights_fn, size, group, shape_extent=None):
    """
    (TSStatic objects, {forest type: [NDJSON line]}, [shape paths used]) for Roadside nodes.
    Items without an object for their slot are skipped. Chained segments (items with a length,
    i.e. guardrails) are stretched along their X axis to span exactly their length and centred on
    their position, when shape_extent(path) -> (min x, max x) knows the model; otherwise a model
    shorter than Segment Length leaves gaps.
    """
    from src.core.roadside import rotation_matrix
    statics, forest, shapes = [], {}, set()
    for ent in roadside_entities:
        for cat, items in ent.roadside.categories.items():
            if len(items) == 0:
                continue
            objects, scale, yaw_off, h_off = ent.export_settings(cat)
            z = np.array(items.z, dtype=np.float64)
            ground = np.isnan(z)
            if ground.any():
                z[ground] = heights_fn(items.xz[ground])
            z = z + h_off
            xyz = to_beam_xyz(items.xz.astype(np.float64), z, size)
            rot = rotation_matrix(items.yaw + yaw_off, items.pitch)
            # A Yaw Offset of +-90 deg lays the model's Y axis along the road: chained segments are then
            # stretched along Y (e.g. jerseybarrier_3m, 3.2 m along Y)
            axis = 1 if abs(np.sin(yaw_off)) > 0.7 else 0
            for i in range(len(items)):
                slot = int(items.variant[i])
                obj = objects[slot] if slot < len(objects) else ""
                if not obj:
                    continue
                r = [round(float(v), 6) for v in rot[i]]
                pos = [round(float(v), 4) for v in xyz[i]]
                if is_shape_path(obj):
                    shapes.add(obj)
                    sc = [scale, scale, scale]
                    ext = None
                    if shape_extent is not None and items.length[i] > 0:
                        ext = shape_extent(obj, axis) if axis else shape_extent(obj)
                    if ext is not None:
                        sx = float(np.clip(items.length[i] * RAIL_OVERLAP / ((ext[1] - ext[0]) * scale), 0.5, 2.0))
                        sc[axis] = scale * sx
                        shift = 0.5 * (ext[0] + ext[1]) * sc[axis]     # model centre -> segment centre
                        # rows 0 / 1 of the rotation matrix: the model's X / Y axis in world space
                        pos = [round(float(xyz[i][k] - rot[i][3 * axis + k] * shift), 4) for k in range(3)]
                    statics.append({"class": "TSStatic", "persistentId": str(uuid.uuid4()), "__parent": group,
                                    "position": pos, "rotationMatrix": r, "scale": [round(v, 5) for v in sc],
                                    "shapeName": obj, "useInstanceRenderData": True})
                else:
                    forest.setdefault(obj, []).append(
                        '{"ctxid":1,"pos":[%.4f,%.4f,%.4f],"rotationMatrix":[%s],"scale":%.4f,"type":%s}'
                        % (pos[0], pos[1], pos[2], ",".join("%.6f" % v for v in r), scale, json.dumps(obj)))
    return statics, forest, sorted(shapes)


def missing_level_shapes(level_dir, shapes):
    """Shape paths under /levels/ that don't exist on disk next to the target level."""
    levels_root = os.path.dirname(os.path.normpath(level_dir))
    missing = []
    for sh in shapes:
        path = sh.replace("\\", "/")
        if path.lower().startswith("/levels/"):
            if not os.path.exists(os.path.join(levels_root, *path[len("/levels/"):].split("/"))):
                missing.append(sh)
    return missing


# ---------------------------------------------------------------------------
# Level export
# ---------------------------------------------------------------------------

def _read_ndjson(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def _write_ndjson(path, objects):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for obj in objects:
            f.write(json.dumps(obj, separators=(",", ":")) + "\n")


def _existing_terrain_blocks(level_dir, own_group_dir):
    found = []
    main = os.path.join(level_dir, "main")
    for root, _dirs, files in os.walk(main):
        if os.path.normpath(root) == os.path.normpath(own_group_dir):
            continue
        if "items.level.json" in files:
            for obj in _read_ndjson(os.path.join(root, "items.level.json")):
                if obj.get("class") == "TerrainBlock":
                    found.append(obj)
    return found


# ---------------------------------------------------------------------------
# Forest
# ---------------------------------------------------------------------------

FOREST_BACKUP = "forest.terrano_backup"


def level_forest_item_types(level_dir):
    """Names of forest item datablocks the level defines (None when it has no managedItemData.json)."""
    path = os.path.join(level_dir, "art", "forest", "managedItemData.json")
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            return set(json.load(f).keys())
    except (OSError, ValueError):
        return None


def _tilted(yaw, normals, align):
    """
    Row-major rotation matrices (rows = local X, Y, Z in world): yaw about Z, then tilted so local
    Z leans `align` (0..1) of the way from straight up to the terrain normal.
    """
    from src.core.foliage import yaw_rotation_matrix
    rot = yaw_rotation_matrix(yaw).reshape(-1, 3, 3)
    up = np.array([0.0, 0.0, 1.0])
    n = (1.0 - align) * up + align * normals
    n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-12)
    axis = np.cross(up, n)
    sin = np.linalg.norm(axis, axis=1)
    cos = n[:, 2]
    k = axis / np.maximum(sin, 1e-12)[:, None]
    K = np.zeros((len(n), 3, 3))
    K[:, 0, 1], K[:, 0, 2], K[:, 1, 2] = -k[:, 2], k[:, 1], -k[:, 0]
    K[:, 1, 0], K[:, 2, 0], K[:, 2, 1] = k[:, 2], -k[:, 1], k[:, 0]
    R = np.eye(3) + sin[:, None, None] * K + (1.0 - cos)[:, None, None] * (K @ K)    # Rodrigues
    return (rot @ np.transpose(R, (0, 2, 1))).reshape(-1, 9)


def terrain_normals(heights_fn, xz, d=1.0):
    """Unit terrain normals in BeamNG axes (x, y = terrain z, up) at world x/z points."""
    xz = np.asarray(xz, np.float64)
    ex, ez = np.array([d, 0.0]), np.array([0.0, d])
    hx = (np.asarray(heights_fn(xz + ex), np.float64) - np.asarray(heights_fn(xz - ex), np.float64)) / (2 * d)
    hz = (np.asarray(heights_fn(xz + ez), np.float64) - np.asarray(heights_fn(xz - ez), np.float64)) / (2 * d)
    n = np.column_stack([-hx, -hz, np.ones(len(xz))])
    return n / np.linalg.norm(n, axis=1, keepdims=True)


def _subset(tier, keep):
    from src.core.foliage import FoliageTier
    return FoliageTier(xz=tier.xz[keep], yaw=tier.yaw[keep], scale=tier.scale[keep], variant=tier.variant[keep],
                       group=tier.group[keep])


def forest_instances(foliage_entities, heights_fn, size, sink=0.0, catalog=None):
    """
    {item type: (pos (n, 3) BeamNG xyz, rot (n, 9) row-major, scale (n,))} for all instances of the
    given Foliage nodes, exactly as the forest files get them (forest_lines formats these; the Real
    preview draws them). Boulders (group 1) take the tier's boulder types. Tiers with `sink` > 0
    (rocks) are sunk by that fraction of their model's height (from the catalog; `sink` m per unit
    scale without it) and tilted to the slope by `align`; others are sunk by `sink` m.
    """
    from src.core.foliage import yaw_rotation_matrix
    parts = {}
    heights = {}
    for ent in foliage_entities:
        params = ent.tier_params()
        ground = None
        for name, tier in ent.foliage.tiers.items():
            tp = params.get(name)
            types = tp.types() if tp is not None else []
            if tp is None or not (types or tp.material_types) or len(tier) == 0:
                continue
            boulders = tp.boulder_type_list()
            if tp.material_types:
                # Species by the ground material under each instance (Types by Material, from the
                # project's Ground Cover layers as exported); unmapped materials use the tier's types
                from src.core.foliage import materials_at
                if ground is None:
                    ground = ent.ground_materials() if hasattr(ent, "ground_materials") else (None, [])
                mats = materials_at(ground[0], ground[1], tier.xz, size)
                names = [None] * len(tier)
                for mat in set(mats):
                    sel = np.flatnonzero(mats == mat)
                    on = tp.types_on(mat)
                    if on:
                        for k, j in zip(sel, tier.type_index(len(on))[sel]):
                            names[k] = on[j]
                bidx = tier.type_index(len(boulders))
                names = [boulders[bidx[i]] if tier.group[i] == 1 and boulders else names[i] for i in range(len(tier))]
                keep = np.array([t is not None for t in names])
                if not keep.all():
                    tier = _subset(tier, keep)
                    names = [t for t in names if t is not None]
            else:
                tidx = tier.type_index(len(types))
                bidx = tier.type_index(len(boulders))
                names = [boulders[bidx[i]] if tier.group[i] == 1 else types[tidx[i]] for i in range(len(tier))]
            z = np.asarray(heights_fn(tier.xz), np.float64)
            scale = tier.scale.astype(np.float64)
            if tp.sink > 0.0:
                for t in set(names):
                    if t not in heights:
                        heights[t] = forest_item_height(catalog, t)
                model_h = np.array([heights[t] if heights[t] is not None else -1.0 for t in names])
                z -= np.where(model_h > 0, tp.sink * scale * model_h, sink * scale)
            else:
                z -= sink
            xyz = to_beam_xyz(tier.xz.astype(np.float64), z, size)
            if tp.align > 0.0:
                rot = _tilted(tier.yaw.astype(np.float64), terrain_normals(heights_fn, tier.xz), tp.align)
            else:
                rot = yaw_rotation_matrix(tier.yaw.astype(np.float64))
            names = np.asarray(names, dtype=object)
            for t in dict.fromkeys(names):        # first-appearance order, as the lines were written
                sel = np.nonzero(names == t)[0]
                parts.setdefault(t, []).append((xyz[sel], np.asarray(rot)[sel], tier.scale[sel]))
    return {t: (np.concatenate([p[0] for p in ps]), np.concatenate([p[1] for p in ps]),
                np.concatenate([p[2] for p in ps])) for t, ps in parts.items()}


def forest_lines(foliage_entities, heights_fn, size, sink=0.0, catalog=None):
    """{item type: [NDJSON line, ...]} for forest_instances()."""
    out = {}
    for t, (xyz, rot, scale) in forest_instances(foliage_entities, heights_fn, size, sink, catalog).items():
        tj = json.dumps(t)
        out[t] = ['{"ctxid":1,"pos":[%.4f,%.4f,%.4f],"rotationMatrix":[%s],"scale":%.4f,"type":%s}'
                  % (xyz[i, 0], xyz[i, 1], xyz[i, 2], ",".join("%.6f" % v for v in rot[i]), scale[i], tj)
                  for i in range(len(xyz))]
    return out


def _has_forest_object(level_dir, own_group_dir):
    main = os.path.join(level_dir, "main")
    for root, _dirs, files in os.walk(main):
        if os.path.normpath(root) == os.path.normpath(own_group_dir):
            continue
        if "items.level.json" in files:
            if any(o.get("class") == "Forest" for o in _read_ndjson(os.path.join(root, "items.level.json"))):
                return True
    return False


def write_forest(level_dir, lines_by_type, mode="replace"):
    """
    Rebuild <level>/forest from the level's original forest plus our instances.

    The first export backs the original forest/ folder up to forest.terrano_backup/ (once);
    every export then starts again from that baseline, so re-exporting never duplicates:
      replace: only our instances (the originals were placed on the old terrain)
      merge:   the original files, with our instances appended per type
    Returns (written files, backup dir).
    """
    forest_dir = os.path.join(level_dir, "forest")
    backup_dir = os.path.join(level_dir, FOREST_BACKUP)
    if not os.path.isdir(backup_dir):
        if os.path.isdir(forest_dir):
            shutil.copytree(forest_dir, backup_dir)
        else:
            os.makedirs(backup_dir)
    os.makedirs(forest_dir, exist_ok=True)
    for f in os.listdir(forest_dir):
        if f.endswith(".forest4.json"):
            os.remove(os.path.join(forest_dir, f))

    written = []
    if mode == "merge":
        for f in os.listdir(backup_dir):
            if f.endswith(".forest4.json"):
                shutil.copy2(os.path.join(backup_dir, f), os.path.join(forest_dir, f))
    for item_type, lines in sorted(lines_by_type.items()):
        path = os.path.join(forest_dir, f"{item_type}.forest4.json")
        prefix = ""
        if os.path.exists(path) and os.path.getsize(path) > 0:
            with open(path, "rb") as fh:
                fh.seek(-1, os.SEEK_END)
                prefix = "" if fh.read(1) == b"\n" else "\n"
        with open(path, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(prefix + "\n".join(lines) + "\n")
        written.append(path)
    return written, backup_dir


def level_terrain_materials(level_dir):
    """internalNames of the level's TerrainMaterials (None when none are found)."""
    root = os.path.join(level_dir, "art", "terrains")
    if not os.path.isdir(root):
        return None
    names = set()
    for dirpath, _dirs, files in os.walk(root):
        for f in files:
            if not f.endswith("materials.json"):
                continue
            try:
                with open(os.path.join(dirpath, f), encoding="utf-8") as fh:
                    data = json.load(fh)
            except (OSError, ValueError):
                continue
            for key, obj in data.items():
                if isinstance(obj, dict) and obj.get("class") == "TerrainMaterial":
                    names.add(obj.get("internalName") or key)
    return names or None


def _write_detail_decals(level_dir, level_name, rows, options):
    """main.decals.json rows plus the DecalData they need (added to the level's managedDecalData.json)."""
    from src.exporters.road_details import write_decals, ensure_decal_data
    files = write_decals(level_dir, rows)
    if not rows:
        return files
    added, missing, materials = ensure_decal_data(level_dir, rows.keys(), options.catalog)
    if added:
        files.append(os.path.join(level_dir, "art", "decals", "managedDecalData.json"))
    if missing:
        options.warnings.append("Decal types (DecalData) not found in the level or the asset library, so "
                                "their decals won't show: " + ", ".join(missing))
    cat = options.catalog
    if cat is not None:
        foreign = set()
        for m in materials.values():
            a = cat.find("material", m, level_name) if m else None
            if a is not None and a.level not in (None, level_name.lower()):
                foreign.add(m)
        if foreign:
            foreign = sorted(foreign)
            options.warnings.append(DECAL_MATERIAL_WARNING + ", ".join(foreign))
    return files


DECAL_MATERIAL_WARNING = ("Road detail decals use materials defined in other levels; define them in this "
                          "level (File > Create BeamNG Level does it) or pick decals of this level: ")


def export_level(level_dir, heightmap, terrain_size, road_entities=(), options=None, foliage_entities=(),
                 ground_entities=(), water_entities=(), roadside_entities=(), building_entities=(),
                 ambience_entities=()):
    """
    Export into an existing BeamNG level folder (e.g. levels/my_map, a copy of a template).

    Writes <terrain_name>.ter/.terrain.json/.terrainheightmap.png at the level root and
    main/MissionGroup/terrano/items.level.json (TerrainBlock + DecalRoads), and declares the
    'terrano' SimGroup in main/MissionGroup/items.level.json. Re-exporting replaces them.
    Returns (success, message, written_files).
    """
    from src.core.exporter import resample_array

    options = options or BeamNGExportOptions()
    options.warnings = []

    def step(frac, label):
        if options.progress is not None:
            options.progress(frac, label)

    level_dir = os.path.normpath(level_dir)
    level_name = os.path.basename(level_dir)
    if not os.path.isdir(level_dir):
        return False, f"Level folder not found: {level_dir}", []
    if not os.path.exists(os.path.join(level_dir, "info.json")):
        options.warnings.append("No info.json in the folder; is this a BeamNG level directory?")

    step(0.0, "Preparing terrain")
    hm = np.asarray(heightmap, dtype=np.float32)
    n_src = hm.shape[0]
    n = options.resolution or auto_resolution(n_src, terrain_size)
    road_masks = None
    if n != n_src:
        hm = resample_array(hm, n)
        if n > n_src and road_entities:
            # Upsampling smooths the editor grid's road benches into ramps: stamp the roads again at
            # the export resolution so the driven surface follows their profiles exactly
            step(0.02, "Carving roads at the export resolution")
            road_masks = []
            hm = recarve_roads(hm, terrain_size, road_entities, road_masks)
        if options.buildings and building_entities:
            from src.exporters.buildings import regrade_lots
            hm = regrade_lots(hm, terrain_size, building_entities, road_entities, road_masks)
    square_size = float(terrain_size) / (n - 1)

    written = []
    name = options.terrain_name
    ter_path = os.path.join(level_dir, f"{name}.ter")
    heights_u16, z0, max_height = quantize_heights(hm)
    step(0.05, "Painting terrain material layers")
    paint = None
    if options.buildings and building_entities:
        from src.exporters.buildings import lot_paint
        paint = lot_paint(building_entities)
    layers, materials = terrain_layer_map(road_entities, n, options.base_material, ground_entities,
                                          road_masks=road_masks, lot_paint=paint, size=terrain_size)
    if len(materials) > 255:
        return False, f"Too many terrain materials ({len(materials)}); BeamNG's layer map holds 255.", []
    known = level_terrain_materials(level_dir)
    if known is not None:
        missing = [m for m in materials if m not in known]
        if missing:
            options.warnings.append("Terrain materials not found in the level's art/terrains material "
                                    "files: " + ", ".join(missing))
    step(0.2, "Writing terrain file")
    write_ter(ter_path, heights_u16, layers, materials)
    written.append(ter_path)

    png_path = os.path.join(level_dir, f"{name}.terrainheightmap.png")
    from src.core.watermark import png_info, TAG
    Image.fromarray(heights_u16.astype(np.uint16)).save(png_path, pnginfo=png_info())
    written.append(png_path)

    meta = {
        "binaryFormat": "version(char), size(unsigned int), heightMap(heightMapSize * heightMapItemSize), "
                        "layerMap(layerMapSize * layerMapItemSize), layerTextureMap(layerMapSize * layerMapItemSize), "
                        "materialNames",
        "datafile": f"/levels/{level_name}/{name}.ter",
        "heightMapItemSize": 2,
        "heightMapSize": n * n,
        "heightmapImage": f"/levels/{level_name}/{name}.terrainheightmap.png",
        "layerMapItemSize": 1,
        "layerMapSize": n * n,
        "materials": materials,
        "size": n,
        "version": TER_VERSION,
    }
    meta_path = os.path.join(level_dir, f"{name}.terrain.json")
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2)
    written.append(meta_path)

    mission = os.path.join(level_dir, "main", "MissionGroup")
    group_dir = os.path.join(mission, GROUP_NAME)
    objects = []
    if options.write_terrain_block:
        others = _existing_terrain_blocks(level_dir, group_dir)
        block = {
            "name": f"{name}_terrain",
            "class": "TerrainBlock",
            "persistentId": str(uuid.uuid4()),
            "__parent": GROUP_NAME,
            "position": [0, 0, round(z0, 4)],
            "maxHeight": max_height,
            "squareSize": square_size,
            "generator": f"{TAG['generator']} {TAG['version']}",       # dynamic field, kept by the editor
            "terrainFile": f"/levels/{level_name}/{name}.ter",
        }
        if options.texture_set:
            block["materialTextureSet"] = options.texture_set
        if others:
            if others[0].get("materialTextureSet") and not options.texture_set:
                block["materialTextureSet"] = others[0]["materialTextureSet"]
            options.warnings.append(
                f"The level already has a TerrainBlock ('{others[0].get('name')}'); "
                "remove or disable it in the World Editor, or the two terrains will overlap.")
        objects.append(block)

    from src.core.foliage import bilinear_heights
    exported = (z0 + heights_u16.astype(np.float64) / 65535.0 * max_height).astype(np.float32)
    heights_fn = lambda xz: bilinear_heights(exported, xz, terrain_size)  # noqa: E731

    bridge_count = 0
    verge_fn = verge_sampler(ground_entities, heights_fn, terrain_size) if road_entities else None
    detail_rows, detail_count = {}, 0
    for i, ent in enumerate(road_entities):
        step(0.3 + 0.2 * i / len(road_entities), f"Road decals and bridges: {ent.name}")
        classes = ent.class_params()
        markings = ent.marking_materials() if hasattr(ent, "marking_materials") else None
        objects += decal_roads(ent.network, terrain_size, classes, GROUP_NAME, options, markings, heights_fn,
                               verge_fn)
        if options.road_details and hasattr(ent, "detail_params"):
            from src.exporters.road_details import (plan_road_details, detail_decal_roads, decal_rows,
                                                    decal_data_rects)
            from src.core.carriageways import drawing_network
            seed = int(ent.get_property("Seed")) * 31 + i
            plan = plan_road_details(*drawing_network(ent.network, classes), ent.detail_params(), seed,
                                     decal_data_rects(options.catalog))
            strips = detail_decal_roads(plan, terrain_size, GROUP_NAME, options.catalog, heights_fn,
                                        options.node_tolerance, key=str(i) if len(road_entities) > 1 else "")
            objects += strips
            for name, rows in decal_rows(plan, terrain_size, heights_fn, seed).items():
                detail_rows.setdefault(name, []).extend(rows)
            detail_count += len(strips) + len(plan.decals)
        if options.ai_roads:
            objects += ai_roads(ent.network, terrain_size, classes, GROUP_NAME, options,
                                key=str(i) if len(road_entities) > 1 else "")
        if options.bridges and hasattr(ent, "bridge_params"):
            decks = bridge_meshroads(ent.network, terrain_size, classes, GROUP_NAME, ent.bridge_params(),
                                     ent.bridge_materials(), options.node_tolerance)
            bridge_count += len(decks)
            objects += decks
    support_files = {}
    if options.bridges and road_entities:
        step(0.5, "Bridge supports")
        supports, support_files = bridge_support_objects(road_entities, terrain_size, heights_fn, GROUP_NAME,
                                                         level_name)
        objects += supports
    written += write_bridge_supports(level_dir, support_files)

    # Terrain decals of the Ground Cover layers (leaves, mud, gravel ...)
    ground_decal_count = 0
    if options.ground_decals and ground_entities:
        from src.exporters.ground_decals import ground_decal_rows
        from src.exporters.road_details import decal_data_rects
        step(0.5, "Terrain decals")
        rows, ground_decal_count, warn = ground_decal_rows(ground_entities, road_entities, terrain_size, heights_fn,
                                                           decal_data_rects(options.catalog))
        options.warnings += warn
        for name, r in rows.items():
            detail_rows.setdefault(name, []).extend(r)

    # Road detail decal instances -> main.decals.json (+ their DecalData), the level's own decals kept
    written += _write_detail_decals(level_dir, level_name, detail_rows, options)

    # Water
    water_count = 0
    if options.water and water_entities:
        step(0.5, "Water")
        wobjs, seas = water_objects(water_entities, terrain_size, GROUP_NAME, options.node_tolerance)
        water_count = len(wobjs)
        objects += wobjs
        planes = _existing_objects(level_dir, group_dir, "WaterPlane")
        if planes:
            z = (planes[0].get("position") or [0, 0, 0])[2]
            options.warnings.append(
                f"The level already has a WaterPlane ('{planes[0].get('name', '')}', z = {z}); everything "
                "below it is under water. Remove it in the World Editor" +
                (" (this export adds its own sea)." if seas else ", or add a Sea to the Water node at that level."))
        for ent in water_entities:
            options.warnings += list(getattr(ent.water, "warnings", []))
        options.warnings += river_mismatch_warnings(water_entities, heights_fn, road_entities)

    # Roadside objects: TSStatics in our group, forest items alongside foliage
    roadside_count, roadside_forest = 0, {}
    if options.roadside and roadside_entities:
        step(0.55, "Roadside objects")
        extent = (lambda path, axis=0: shape_extent_x(options.catalog, path, axis)) if options.catalog is not None else None
        statics, roadside_forest, shapes = roadside_objects(roadside_entities, heights_fn, terrain_size, GROUP_NAME,
                                                            extent)
        objects += statics
        roadside_count = len(statics) + sum(len(v) for v in roadside_forest.values())
        if options.catalog is not None:
            missing = [sh for sh in shapes if options.catalog.shape(sh) is None]
            if missing:
                options.warnings.append("Shapes not found in the game, mods or project: " + ", ".join(missing))
        else:
            missing = missing_level_shapes(level_dir, shapes)
            if missing:
                options.warnings.append("Shapes not found next to this level (fine only if they ship with the "
                                        "game): " + ", ".join(missing))

    # Buildings: a Prefab per lot (the templates written as prefab files), driveways, forest items
    building_count = 0
    if options.buildings and building_entities:
        step(0.6, "Buildings")
        from src.exporters.buildings import building_objects, write_prefabs
        bx = building_objects(building_entities, terrain_size, GROUP_NAME, level_name, options.catalog, heights_fn)
        objects += bx.objects
        building_count = bx.lots
        options.warnings += bx.warnings
        written += write_prefabs(level_dir, bx.prefab_files)
        for t, ls in bx.forest.items():
            roadside_forest.setdefault(t, []).extend(ls)
        if options.catalog is not None:
            missing = sorted(sh for sh in bx.shapes if options.catalog.shape(sh) is None)
            missing += sorted(pf for pf in bx.prefabs if options.catalog.prefab(pf) is None)
            if missing:
                options.warnings.append("Building shapes / prefabs not found in the game, mods or project: "
                                        + ", ".join(missing))

    # Foliage -> forest/*.forest4.json, heights from the exported (quantised) terrain
    foliage_count = 0
    if (options.foliage and foliage_entities) or roadside_forest:
        step(0.65, "Foliage (forest items)")
        lines = forest_lines(foliage_entities, heights_fn, terrain_size, sink=options.foliage_sink,
                             catalog=options.catalog) \
            if options.foliage else {}
        foliage_count = sum(len(v) for v in lines.values())
        for t, ls in roadside_forest.items():
            lines.setdefault(t, []).extend(ls)
        if lines:
            # Without a foliage export, roadside forest items are added to the level's own forest
            mode = options.forest_mode if (options.foliage and foliage_entities) else "merge"
            files, _backup = write_forest(level_dir, lines, mode)
            written += files
            if mode == "replace":
                options.warnings.append(f"The level's own forest items were removed from forest/ "
                                        f"(the originals are kept in {FOREST_BACKUP}/; choose 'keep and add' "
                                        "to export them too).")
            if options.catalog is not None:
                missing = sorted(t for t in lines if options.catalog.find("forest_item", t) is None)
                if missing:
                    options.warnings.append("Forest item types not found in the game, mods or project: "
                                            + ", ".join(missing))
                known = None
            else:
                known = level_forest_item_types(level_dir)
            if known is not None:
                missing = sorted(t for t in lines if t not in known)
                if missing:
                    options.warnings.append(
                        "Forest item types not defined in art/forest/managedItemData.json (fine only if "
                        "they come from the game's common content): " + ", ".join(missing))
            if not _has_forest_object(level_dir, group_dir):
                objects.append({"name": "theForest", "class": "Forest", "persistentId": str(uuid.uuid4()),
                                "__parent": GROUP_NAME})

    # Grass: GroundCover objects copied from presets and retargeted to the Ground Cover layers
    grass_count = 0
    if options.grass and ground_entities:
        step(0.85, "Grass (GroundCover)")
        grass = groundcover_objects(ground_entities, options, GROUP_NAME, level_name, painted=set(materials))
        grass_count = len(grass)
        objects += grass

    # Ambient sound: SFXSpace zones and SFXEmitters in our group, dynamicAudioEmitters/ files
    audio = None
    if options.ambience and ambience_entities:
        step(0.9, "Ambient sound")
        from src.exporters.ambience import export_ambience
        audio_objects, audio_files, audio = export_ambience(
            level_dir, group_dir, ambience_entities, foliage_entities if options.foliage else (), terrain_size,
            GROUP_NAME, (float(exported.min()), float(exported.max())), options, extra_forest_types=list(roadside_forest))
        objects += audio_objects
        written += audio_files

    step(0.95, "Writing mission objects")
    items_path = os.path.join(group_dir, "items.level.json")
    _write_ndjson(items_path, objects)
    written.append(items_path)

    # Declare the group in MissionGroup (once)
    parent_items = os.path.join(mission, "items.level.json")
    parent = _read_ndjson(parent_items)
    if not any(o.get("name") == GROUP_NAME and o.get("class") == "SimGroup" for o in parent):
        # Append one line; never rewrite the level's own objects
        from src.core.watermark import TAG
        line = json.dumps({"name": GROUP_NAME, "class": "SimGroup", "persistentId": str(uuid.uuid4()),
                           "__parent": "MissionGroup", "generator": f"{TAG['generator']} {TAG['version']}"},
                          separators=(",", ":"))
        os.makedirs(mission, exist_ok=True)
        needs_newline = False
        if os.path.exists(parent_items) and os.path.getsize(parent_items) > 0:
            with open(parent_items, "rb") as f:
                f.seek(-1, os.SEEK_END)
                needs_newline = f.read(1) != b"\n"
        with open(parent_items, "a", encoding="utf-8") as f:
            f.write(("\n" if needs_newline else "") + line + "\n")
        written.append(parent_items)

    road_count = sum(len(e.network.roads) for e in road_entities)
    msg = (f"Exported {n}x{n} terrain ({square_size:.3f} m/px, height {z0:.1f}..{z0 + max_height:.1f} m), "
           f"{road_count} roads ({bridge_count} bridges with {len(support_files)} support structures, "
           f"{detail_count:,} road detail decals), "
           f"{ground_decal_count:,} terrain decals, "
           f"{water_count} water objects, "
           f"{roadside_count:,} roadside objects, {building_count:,} building lots, "
           f"{foliage_count:,} foliage instances and {grass_count} grass "
           f"(GroundCover) objects" + (f", {audio['zones']} sound zones, {audio['emitters']} sound emitters and "
                                       f"{audio['ribbons']} river sound ribbons" if audio else "") + f" to {level_dir}")
    if options.warnings:
        msg += "\n\nWarnings:\n- " + "\n- ".join(options.warnings)
    step(1.0, "Done")
    return True, msg, written
