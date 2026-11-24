"""
PreviewScene: everything the Real preview draws, built with the exporter's own functions so the
preview shows what gets exported (BeamNG frame: x east, y north, z up, origin at the terrain corner).

Parts are built independently and carry a signature of their inputs, so an edit rebuilds only the
parts it touches (build_preview_scene(..., previous=scene) reuses unchanged parts).
"""
import hashlib
import math
from dataclasses import dataclass, field

import numpy as np

GROUP = "preview"


@dataclass
class TerrainMat:
    name: str
    color: tuple = (107, 102, 84)           # base colour 0..255 (what the base map paints)
    roughness: float = 0.8
    detail: str = None                      # texture vpaths
    detail_normal: str = None
    macro: str = None
    detail_size: float = 2.0                # m per texture repeat
    macro_size: float = 60.0
    detail_strength: tuple = (0.4, 0.0)     # (near, far)
    macro_strength: tuple = (0.15, 0.2)
    normal_strength: tuple = (1.0, 0.0)
    detail_distances: tuple = (0.0, 0.0, 50.0, 100.0)   # fade in from..to, fade out from..to (m)
    macro_distances: tuple = (0.0, 10.0, 100.0, 3000.0)
    found: bool = False


@dataclass
class Sky:
    preset: str = "Afternoon"
    sun_dir: tuple = (0.0, -0.6, 0.8)       # unit vector towards the sun
    fog_density: float = 0.0002
    fog_color: tuple = (0.741, 0.816, 0.925)
    fog_height: float = 1000.0              # LevelInfo fogAtmosphereHeight (m)
    sun_color: tuple = (1.0, 0.93, 0.85)
    ambient: tuple = (0.42, 0.46, 0.55)
    zenith: tuple = (0.24, 0.42, 0.72)
    horizon: tuple = (0.70, 0.79, 0.90)
    # Physical scale (the colours above are sRGB-ish display values): sun illuminance on a surface
    # facing it, and the sky luminance a colour of 1.0 stands for
    sun_lux: float = 100000.0
    sky_nits: float = 18000.0


@dataclass
class Terrain:
    size: float
    heights: np.ndarray                     # (n, n) float32, row = y index, col = x index
    layers: np.ndarray                      # (m, m) uint8 index into materials, m >= n (export resolution)
    materials: list                         # [TerrainMat]
    base_rgb: np.ndarray                    # (m, m, 3) uint8, row = y index
    base_rough: np.ndarray                  # (m, m) uint8
    ao: np.ndarray = None                   # (k, k) float32 0..1 large-scale sky visibility (lighting.terrain_ao)

    @property
    def n(self):
        return self.heights.shape[0]

    def height_at(self, x, y):
        """
        Terrain height at BeamNG x/y (scalars or arrays) on the rendered mesh: each cell is split
        along its (x0, y0)-(x0+1, y0+1) diagonal, as the renderer triangulates it. Bilinear heights
        differ from those triangles by up to a quarter of the cell's twist (tens of cm on road
        benches at coarse resolutions), which sank draped decals into the ground in a sawtooth.
        """
        n = self.n
        cell = self.size / (n - 1)
        fx = np.clip(np.asarray(x, np.float64) / cell, 0, n - 1.000001)
        fy = np.clip(np.asarray(y, np.float64) / cell, 0, n - 1.000001)
        x0, y0 = np.floor(fx).astype(np.intp), np.floor(fy).astype(np.intp)
        tx, ty = fx - x0, fy - y0
        h = self.heights
        h00, h10, h01, h11 = h[y0, x0], h[y0, x0 + 1], h[y0 + 1, x0], h[y0 + 1, x0 + 1]
        lower = tx >= ty                                  # triangle (x0,y0) (x0+1,y0) (x0+1,y0+1)
        return np.where(lower, h00 + tx * (h10 - h00) + ty * (h11 - h10),
                        h00 + ty * (h01 - h00) + tx * (h11 - h01))

    def heights_xy(self, xy):
        """Heights at BeamNG x/y points (n, 2)."""
        xy = np.asarray(xy, np.float64)
        return self.height_at(xy[:, 0], xy[:, 1])

    def world_heights(self, xz):
        """Heights at editor-world x/z points, as the exporter's heights_fn takes them."""
        from src.core.foliage import bilinear_heights
        return bilinear_heights(self.heights, np.asarray(xz, np.float64), self.size)


@dataclass
class Instances:
    """All instances of one shape (forest item name or TSStatic shape path)."""
    ref: str
    pos: np.ndarray                         # (n, 3)
    rot: np.ndarray                         # (n, 9) row-major; row k = model axis k in world
    scale: np.ndarray                       # (n, 3)
    kind: str = "forest"                    # forest | static


@dataclass
class PreviewScene:
    size: float = 1000.0
    terrain: Terrain = None
    decals: list = field(default_factory=list)        # DecalRoad dicts, drawn in list order
    meshroads: list = field(default_factory=list)     # MeshRoad dicts (bridge decks)
    structures: list = field(default_factory=list)    # bridge supports: {material, positions, normals, uvs, indices}
    instances: list = field(default_factory=list)     # [Instances]
    water: list = field(default_factory=list)         # River / WaterBlock / WaterPlane dicts
    grass: list = field(default_factory=list)         # GroundCover dicts (Types moved onto layers)
    sky: Sky = field(default_factory=Sky)
    keys: dict = field(default_factory=dict)          # part -> input signature
    warnings: list = field(default_factory=list)
    deck_map: np.ndarray = None                       # (n, n) bridge deck surface height, NaN elsewhere
    lot_rows: dict = field(default_factory=dict)      # (entity id, lot index) -> rows in `instances` (live moves)

    def drive_height(self, x, y):
        """Height a vehicle drives at: the terrain, or a bridge deck above it."""
        t = self.terrain
        h = float(t.height_at(x, y))
        if self.deck_map is not None:
            n = t.n
            c = int(round(float(np.clip(x / t.size * (n - 1), 0, n - 1))))
            r = int(round(float(np.clip(y / t.size * (n - 1), 0, n - 1))))
            d = self.deck_map[r, c]
            if np.isfinite(d):
                h = max(h, float(d))
        return h


def deck_heights(meshroads, terrain):
    """(n, n) top-surface height of bridge decks (MeshRoads) on the terrain grid, NaN elsewhere."""
    from src.preview.ribbons import meshroad_box
    n = terrain.n
    out = np.full((n, n), np.nan, np.float32)
    cell = terrain.size / (n - 1)
    for obj in meshroads:
        box = meshroad_box(obj)
        if box is None:
            continue
        pos, _nrm, _uv, idx = box.surfaces["top"]
        # sample each top triangle densely enough to touch every cell under it
        tri = pos[idx]                                    # (m, 3, 3)
        k = max(int(np.ceil(np.max(np.linalg.norm(tri[:, 1] - tri[:, 0], axis=1)) / (cell * 0.5))), 2)
        u, v = np.meshgrid(np.linspace(0, 1, k + 1), np.linspace(0, 1, k + 1))
        keep = (u + v) <= 1.0
        u, v = u[keep], v[keep]
        p = (tri[:, None, 0] * (1 - u - v)[None, :, None] + tri[:, None, 1] * u[None, :, None]
             + tri[:, None, 2] * v[None, :, None]).reshape(-1, 3)
        c = np.clip(np.rint(p[:, 0] / cell).astype(np.intp), 0, n - 1)
        r = np.clip(np.rint(p[:, 1] / cell).astype(np.intp), 0, n - 1)
        cur = out[r, c]
        out[r, c] = np.where(np.isnan(cur), p[:, 2], np.fmax(cur, p[:, 2]))
    return out


# -- signatures ---------------------------------------------------------------------------------
def _sig(*parts):
    h = hashlib.sha1()
    for p in parts:
        if isinstance(p, np.ndarray):
            a = np.ascontiguousarray(p)
            h.update(str((a.shape, a.dtype)).encode())
            h.update(a[:: max(1, a.shape[0] // 256)].tobytes())
        else:
            h.update(repr(p).encode())
    return h.hexdigest()


def lot_terrain_signature(ent):
    """What the terrain part reads from a Buildings / Props node: the pads it paints and grades. A prop
    without a pad material or levelling moves without rebuilding the terrain."""
    lots = getattr(ent, "lots", None)
    rows = lots.to_dict() if lots is not None else []
    graded = {id(l) for l in (ent.graded_lots() if hasattr(ent, "graded_lots") else [])}
    keep = [r for r, l in zip(rows, lots.lots if lots is not None else [])
            if r.get("terrain_material") or r.get("driveways") or id(l) in graded]
    return (getattr(ent, "id", None), repr(keep))


def _ent_sig(ent, attr, *extra):
    return (getattr(ent, "id", None), id(getattr(ent, attr, None)), getattr(ent, "_revision", None)) + extra


def sky_params(preset):
    from src.exporters.beamng_level import SKY_PRESETS
    az, el, _tod, fog, _clouds = SKY_PRESETS.get(preset, SKY_PRESETS["Afternoon"])
    a, e = math.radians(az), math.radians(el)
    sun = (math.sin(a) * math.cos(e), math.cos(a) * math.cos(e), math.sin(e))
    low = 1.0 - min(max(el, 0.0), 60.0) / 60.0          # warmer, dimmer light when the sun is low
    sun_color = (1.0, 0.93 - 0.18 * low, 0.85 - 0.35 * low)
    horizon = (0.70 + 0.2 * low, 0.79 + 0.02 * low, 0.90 - 0.15 * low)
    # Clear-sky orders of magnitude: ~100 klux of sun overhead, less through more air near the horizon;
    # the sky dims too as the sun goes down
    s_el = math.sin(max(e, 0.0))
    sun_lux = 105000.0 * min(1.0, 0.25 + 1.5 * s_el)
    sky_nits = 18000.0 * (0.35 + 0.65 * min(1.0, 2.5 * s_el))
    return Sky(preset=preset, sun_dir=sun, fog_density=fog, sun_color=sun_color,
               ambient=(0.54 + 0.04 * low, 0.58, 0.68 - 0.06 * low), horizon=horizon,
               sun_lux=sun_lux, sky_nits=sky_nits)


# -- parts ----------------------------------------------------------------------------------------
def terrain_material(catalog, name):
    """TerrainMat for a terrain material name (detail/macro textures and blend settings)."""
    from src.exporters.beamng_level import _absolutize
    tm = TerrainMat(name)
    a = catalog.find("terrain_material", name) if catalog is not None else None
    obj = catalog.definition(a) if a is not None else None
    if not isinstance(obj, dict):
        return tm, None
    obj = _absolutize(obj, a.vpath)
    tm.found = True

    def tex(*keys):
        for k in keys:
            v = obj.get(k)
            if isinstance(v, str) and v:
                p = v.lstrip("/")
                try:
                    if catalog.vfs.exists(p):
                        return p
                except Exception:
                    pass
        return None

    def num(keys, default):
        for k in keys:
            v = obj.get(k)
            try:
                if v is not None:
                    return float(v[0] if isinstance(v, list) else v)
            except (TypeError, ValueError):
                pass
        return default

    def pair(key, default):
        v = obj.get(key)
        if isinstance(v, list) and len(v) >= 2:
            return float(v[0]), float(v[1])
        return default

    def quad(key, default):
        v = obj.get(key)
        if isinstance(v, list) and len(v) >= 4:
            return tuple(float(x) for x in v[:4])
        return default

    tm.detail = tex("baseColorDetailTex", "detailMap")
    tm.detail_normal = tex("normalDetailTex", "normalMap")
    tm.macro = tex("baseColorMacroTex", "macroMap")
    tm.detail_size = num(("baseColorDetailTexSize", "detailSize"), 2.0)
    tm.macro_size = num(("baseColorMacroTexSize", "macroSize"), 60.0)
    if "detailStrength" in obj and "baseColorDetailStrength" not in obj:
        s = num(("detailStrength",), 0.6)
        tm.detail_strength = (s, s)
    else:
        tm.detail_strength = pair("baseColorDetailStrength", (0.4, 0.0))
    if "macroStrength" in obj and "baseColorMacroStrength" not in obj:
        s = num(("macroStrength",), 0.15)
        tm.macro_strength = (s, s)
    else:
        tm.macro_strength = pair("baseColorMacroStrength", (0.15, 0.2))
    tm.normal_strength = pair("normalDetailStrength", (1.0, 0.0))
    dd = num(("detailDistance",), None)
    tm.detail_distances = quad("detailDistances", (0.0, 0.0, dd / 2, dd) if dd else (0.0, 0.0, 50.0, 100.0))
    md = num(("macroDistance",), None)
    tm.macro_distances = quad("macroDistances", (0.0, 0.0, md / 2, md) if md else (0.0, 10.0, 100.0, 3000.0))
    return tm, (a, obj)


LAYER_MAP_MAX = 2048        # px: the preview's material layer map (the export's goes to 4096)


def build_terrain(heightmap, size, road_entities, ground_entities, catalog, base_material="Grass",
                  building_entities=()):
    from src.exporters.beamng import auto_resolution, recarve_roads, terrain_layer_map
    from src.exporters.beamng_level import ground_layer_colors, material_base_colors
    from src.exporters.terrain_maps import base_map_px, terrain_base_maps, paved_materials
    hm = np.ascontiguousarray(np.asarray(heightmap, np.float32))
    n = hm.shape[0]
    # Paint materials at the export resolution, roads from masks carved at it, as the export does
    m = min(auto_resolution(n, size), LAYER_MAP_MAX)
    road_masks, fine = None, hm
    if m > n and any(getattr(e, "network", None) is not None for e in road_entities):
        from src.core.exporter import resample_array
        road_masks = []
        fine = recarve_roads(resample_array(hm, m), size, road_entities, road_masks)
        if building_entities:
            from src.exporters.buildings import regrade_lots
            fine = regrade_lots(fine, size, building_entities, road_entities, road_masks)
    else:
        m = n
    from src.exporters.buildings import lot_paint
    layers, names = terrain_layer_map(road_entities, m, base_material, ground_entities, road_masks=road_masks,
                                      lot_paint=lot_paint(building_entities), size=size)
    mats, defs, levels = [], {}, set()
    for name in names:
        tm, found = terrain_material(catalog, name)
        mats.append(tm)
        if found is not None:
            a, obj = found
            defs[name] = dict(obj, internalName=name)
            if a.level:
                levels.add(a.level)
        else:
            defs[name] = {"internalName": name}
    colors = material_base_colors(catalog, defs, ground_layer_colors(ground_entities), levels) \
        if catalog is not None else {}
    for tm in mats:
        rgb, rough = colors.get(tm.name.lower(), ((107, 102, 84), 0.8))
        if catalog is None:                              # no asset library: Ground Cover preview colours
            lc = ground_layer_colors(ground_entities).get(tm.name)
            if lc:
                rgb = tuple(int(c * 255) for c in lc[:3])
        tm.color, tm.roughness = tuple(rgb), float(rough)
    gms = {k: d.get("groundmodelName") for k, d in defs.items()}
    b, r = terrain_base_maps(layers, [tm.color for tm in mats], [tm.roughness for tm in mats], size,
                             heightmap=fine, px=base_map_px(m), flip=False,
                             paved=paved_materials([tm.name for tm in mats], gms))
    from src.preview.lighting import terrain_ao
    return Terrain(float(size), hm, layers, mats, np.asarray(b), np.asarray(r), terrain_ao(hm, float(size)))


def build_roads(road_entities, terrain, catalog, ground_entities=()):
    """(DecalRoads in draw order (back to front), MeshRoad bridge decks)."""
    from src.exporters.beamng import BeamNGExportOptions, decal_roads, bridge_meshroads, verge_sampler
    opts = BeamNGExportOptions(catalog=catalog, ai_roads=True)
    # Grass or dirt edge blends by the ground beside the road, as the export picks them
    verge_fn = verge_sampler(ground_entities, terrain.world_heights, terrain.size)
    decals, decks, instances = [], [], []
    for i, ent in enumerate(road_entities):
        net = getattr(ent, "network", None)
        if net is None or not net.roads:
            continue
        classes = ent.class_params()
        markings = ent.marking_materials() if hasattr(ent, "marking_materials") else None
        decals += decal_roads(net, terrain.size, classes, GROUP, opts, markings,
                              heights_fn=terrain.world_heights, verge_fn=verge_fn)
        if hasattr(ent, "bridge_params"):
            decks += bridge_meshroads(net, terrain.size, classes, GROUP, ent.bridge_params(),
                                      ent.bridge_materials())
        if hasattr(ent, "detail_params"):
            decals_k, inst_k = build_road_details(ent, i, len(road_entities), classes, terrain, catalog)
            decals += decals_k
            instances += inst_k
    # BeamNG draws lower renderPriority on top: draw higher priorities first. Decal instances are
    # drawn after all DecalRoads (their own render bin in the game), in the same order among themselves
    decals.sort(key=lambda d: -int(d.get("renderPriority", 10)))
    instances.sort(key=lambda d: -int(d.get("renderPriority", 10)))
    return decals + instances, decks


def build_bridge_supports(road_entities, terrain):
    """Bridge substructure meshes as the export writes them (one dict per span and material), in the
    level's frame."""
    from src.exporters.beamng import bridge_support_meshes
    out = []
    for _name, origin, meshes, mats, _kind in bridge_support_meshes(road_entities, terrain.size,
                                                                    terrain.world_heights):
        for slot, (p, n, uv, idx) in meshes.items():
            out.append({"material": mats[slot], "positions": (p + np.asarray(origin, np.float32)).astype(np.float32),
                        "normals": n, "uvs": uv, "indices": idx})
    return out


def build_road_details(ent, i, count, classes, terrain, catalog):
    """Tyre mark / crack DecalRoads and decal instance dicts (class "DecalInstance") as exported for
    the i-th of `count` Road Network nodes."""
    from src.exporters.road_details import (plan_road_details, detail_decal_roads, decal_rows,
                                            decal_data_rects)
    from src.core.carriageways import drawing_network
    seed = int(ent.get_property("Seed")) * 31 + i
    plan = plan_road_details(*drawing_network(ent.network, classes), ent.detail_params(), seed,
                             decal_data_rects(catalog))
    roads = detail_decal_roads(plan, terrain.size, GROUP, catalog, terrain.world_heights,
                               key=str(i) if count > 1 else "")
    return roads, _decal_instances(decal_rows(plan, terrain.size, terrain.world_heights, seed), catalog)


def _decal_instances(rows_by_name, catalog):
    """Decal instance dicts (class "DecalInstance") from {DecalData name: main.decals.json rows}."""
    out = []
    for name, rows in rows_by_name.items():
        info = _decal_data(catalog, name)
        if info is None:
            continue
        mat, prio, rects = info
        for r in rows:
            u = rects[int(r[0])] if int(r[0]) < len(rects) else rects[0]
            out.append({"class": "DecalInstance", "material": mat, "renderPriority": prio, "size": r[1],
                        "position": r[3:6], "normal": r[6:9], "tangent": r[9:12], "uv": u})
    return out


def build_ground_decals(ground_entities, road_entities, terrain, catalog):
    """Decal instance dicts of the Ground Cover layers' terrain decals, as exported."""
    from src.exporters.ground_decals import ground_decal_rows
    from src.exporters.road_details import decal_data_rects
    if catalog is None:
        return []
    rows, _n, _w = ground_decal_rows(ground_entities, road_entities, terrain.size, terrain.world_heights,
                                     decal_data_rects(catalog))
    out = _decal_instances(rows, catalog)
    out.sort(key=lambda d: -int(d.get("renderPriority", 10)))
    return out


def _decal_data(catalog, name):
    """(material, renderPriority, texture rectangles [u, v, du, dv]) of a DecalData, or None."""
    a = catalog.find("decal", name) if catalog is not None else None
    obj = catalog.definition(a) if a is not None else None
    if not isinstance(obj, dict) or not obj.get("material"):
        return None
    rects = [list(map(float, r))[:4] for r in obj.get("textureCoords") or []
             if isinstance(r, (list, tuple)) and len(r) >= 4] or [[0.0, 0.0, 1.0, 1.0]]
    try:
        prio = int(float(obj.get("renderPriority", 10)))
    except (TypeError, ValueError):
        prio = 10
    return str(obj["material"]), prio, rects


def build_foliage(foliage_entities, terrain, catalog, sink=0.15):
    from src.exporters.beamng import forest_instances
    out = []
    for t, (pos, rot, scale) in forest_instances(foliage_entities, terrain.world_heights, terrain.size, sink,
                                                  catalog).items():
        out.append(Instances(t, pos.astype(np.float64), rot.astype(np.float64),
                             np.repeat(np.asarray(scale, np.float64)[:, None], 3, axis=1), "forest"))
    return out


def build_roadside(roadside_entities, terrain, catalog):
    import json
    from src.exporters.beamng import roadside_objects, shape_extent_x
    extent = (lambda p, axis=0: shape_extent_x(catalog, p, axis)) if catalog is not None else None
    statics, forest, _shapes = roadside_objects(roadside_entities, terrain.world_heights, terrain.size, GROUP, extent)
    groups = {}
    for o in statics:
        groups.setdefault(o["shapeName"], []).append((o["position"], o["rotationMatrix"], o["scale"]))
    out = [Instances(ref, np.array([g[0] for g in items], np.float64), np.array([g[1] for g in items], np.float64),
                     np.array([g[2] for g in items], np.float64), "static") for ref, items in groups.items()]
    for t, lines in forest.items():
        rows = [json.loads(line) for line in lines]
        out.append(Instances(t, np.array([r["pos"] for r in rows], np.float64),
                             np.array([r["rotationMatrix"] for r in rows], np.float64),
                             np.repeat(np.array([[r["scale"]] for r in rows], np.float64), 3, axis=1), "forest"))
    return out


def build_buildings(building_entities, terrain, catalog):
    """
    (Instances of every lot's objects, driveway DecalRoads drawn first (under the roads),
    {(entity id, lot index): [(index into the Instances list, row, prim pos, prim rotation, prim scale)]}:
    where each lot's objects are, so the Real view can move a dragged prop without a rebuild).
    """
    from src.exporters.buildings import preview_instances, building_objects
    index = {}
    statics, forest = preview_instances(building_entities, terrain.size, catalog, index=index)
    out, where = [], {}
    for kind, groups in (("static", statics), ("forest", forest)):
        for ref, rows in groups.items():
            where[(kind, ref)] = len(out)
            out.append(Instances(ref, np.array([r[0] for r in rows], np.float64),
                                 np.array([r[1] for r in rows], np.float64),
                                 np.array([r[2] for r in rows], np.float64), kind))
    lot_rows = {key: [(where[(kind, ref)], row, pp, pr, ps) for kind, ref, row, pp, pr, ps in rows]
                for key, rows in index.items()}
    bx = building_objects(building_entities, terrain.size, GROUP, "preview", catalog, terrain.world_heights,
                          expand=True)
    drives = [o for o in bx.objects if o.get("class") == "DecalRoad"]
    return out, drives, lot_rows


def build_water(water_entities, terrain):
    from src.exporters.beamng import water_objects
    objs, _seas = water_objects(water_entities, terrain.size, GROUP)
    return objs


def build_grass(ground_entities, catalog):
    from src.exporters.beamng import BeamNGExportOptions, groundcover_objects
    if catalog is None:
        return []
    opts = BeamNGExportOptions(catalog=catalog)
    objs = groundcover_objects(ground_entities, opts, GROUP)
    for o in objs:          # remember where the preset came from (its material lives in that level)
        o.setdefault("_level", opts.grass_materials.get(o.get("material"), None))
    return objs


# -- whole scene ----------------------------------------------------------------------------------
def keep_out_signature(entity):
    from src.core.foliage import keep_out_signature as sig
    return sig(entity) if hasattr(entity, "preceding") else ()


def build_preview_scene(heightmap, size, road_entities=(), foliage_entities=(), ground_entities=(),
                        water_entities=(), roadside_entities=(), catalog=None, sky="Afternoon",
                        base_material="Grass", previous=None, progress=None, building_entities=()):
    """
    Build (or update `previous`) the preview scene. progress(fraction, label) between parts.
    Parts whose inputs are unchanged are taken from `previous`.
    """
    def step(f, label):
        if progress is not None:
            progress(f, label)

    prev = previous or PreviewScene()
    sc = PreviewScene(size=float(size), sky=sky_params(sky))
    cat_id = id(catalog)
    hm = np.asarray(heightmap, np.float32)
    k_ter = _sig(hm, float(size), base_material, cat_id,
                 [_ent_sig(e, "road_masks", repr(e.class_params())) for e in road_entities],
                 [_ent_sig(e, "index_map", repr(e.layer_params())) for e in ground_entities],
                 [lot_terrain_signature(e) for e in building_entities])
    step(0.0, "Terrain materials")
    if prev.terrain is not None and prev.keys.get("terrain") == k_ter:
        sc.terrain = prev.terrain
    else:
        sc.terrain = build_terrain(hm, size, road_entities, ground_entities, catalog, base_material,
                                   building_entities)
    sc.keys["terrain"] = k_ter
    t = sc.terrain

    parts = (
        ("roads", 0.35, "Road decals", lambda: build_roads(road_entities, t, catalog, ground_entities),
         [repr([e.layer_colors() for e in ground_entities if hasattr(e, "layer_colors")])] + [_ent_sig(e, "network", repr(e.class_params()),
                   repr(e.marking_materials() if hasattr(e, "marking_materials") else None),
                   repr(e.bridge_params() if hasattr(e, "bridge_params") else None),
                   repr(e.bridge_materials() if hasattr(e, "bridge_materials") else None),
                   repr(e.detail_params() if hasattr(e, "detail_params") else None),
                   e.get_property("Seed")) for e in road_entities]),
        ("bridges", 0.4, "Bridge supports", lambda: build_bridge_supports(road_entities, t),
         [_ent_sig(e, "network", repr(e.bridge_params() if hasattr(e, "bridge_params") else None),
                   repr(e.bridge_materials() if hasattr(e, "bridge_materials") else None))
          for e in road_entities]),
        ("foliage", 0.5, "Foliage", lambda: build_foliage(foliage_entities, t, catalog),
         [_ent_sig(e, "foliage", repr(e.tier_params())) for e in foliage_entities]
         + [_ent_sig(e, "index_map", repr(e.layer_params())) for e in ground_entities
            if any(tp.material_types for f in foliage_entities for tp in f.tier_params().values())]),
        ("roadside", 0.7, "Roadside objects", lambda: build_roadside(roadside_entities, t, catalog),
         [_ent_sig(e, "roadside", repr([e.export_settings(c) for c in e.roadside.categories])
                   if getattr(e, "roadside", None) else None) for e in roadside_entities]),
        ("buildings", 0.75, "Buildings", lambda: build_buildings(building_entities, t, catalog),
         [_ent_sig(e, "lots", repr(e.properties.get("Driveway Material", {}).get("value")),
                   repr(e.properties.get("Paved Driveway Material", {}).get("value"))) for e in building_entities]),
        ("water", 0.8, "Water", lambda: build_water(water_entities, t),
         [_ent_sig(e, "water") for e in water_entities]),
        ("ground_decals", 0.85, "Terrain decals",
         lambda: build_ground_decals(ground_entities, road_entities, t, catalog),
         [_ent_sig(e, "index_map", repr(e.layer_params())) for e in ground_entities]
         + [_ent_sig(e, "road_masks") for e in road_entities]
         + [keep_out_signature(e) for e in ground_entities]),
        ("grass", 0.9, "Grass", lambda: build_grass(ground_entities, catalog),
         [_ent_sig(e, "index_map", repr(e.grass_presets() if hasattr(e, "grass_presets") else None))
          for e in ground_entities]),
    )
    for name, frac, label, fn, inputs in parts:
        key = _sig(k_ter, cat_id, inputs)
        step(frac, label)
        if prev.keys.get(name) == key:
            value = getattr(prev, "_part_" + name)
        else:
            try:
                value = fn()
            except Exception as e:          # one broken part must not hide the rest
                sc.warnings.append(f"{label}: {e}")
                value = ([], []) if name == "roads" else ([], [], {}) if name == "buildings" else []
        setattr(sc, "_part_" + name, value)
        sc.keys[name] = key
    sc.decals, sc.meshroads = sc._part_roads
    sc.structures = list(sc._part_bridges)
    sc.decals = list(sc._part_buildings[1]) + list(sc.decals) + list(sc._part_ground_decals)
    if prev.keys.get("roads") == sc.keys["roads"] and prev.deck_map is not None:
        sc.deck_map = prev.deck_map
    elif sc.meshroads:
        sc.deck_map = deck_heights(sc.meshroads, t)
    sc.instances = list(sc._part_foliage) + list(sc._part_roadside) + list(sc._part_buildings[0])
    offset = len(sc._part_foliage) + len(sc._part_roadside)
    sc.lot_rows = {k: [(offset + i, row, pp, pr, ps) for i, row, pp, pr, ps in rows]
                   for k, rows in sc._part_buildings[2].items()}
    sc.water = sc._part_water
    sc.grass = sc._part_grass
    step(1.0, "Scene ready")
    return sc
