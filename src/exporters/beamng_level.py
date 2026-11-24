"""
Create a complete BeamNG level from scratch.

1. Write a level skeleton modelled on the game's own template level (content/levels/template.zip):
   info.json, main/items.level.json -> MissionGroup -> level_objects/{terrain, vegetation, Water,
   sky_and_sun} (ScatterSky, TimeOfDay, LevelInfo, CloudLayer, Forest), PlayerDropPoints with a
   SpawnSphere, CameraBookmarks and the AI waypoint groups. No template textures are copied.
2. Run the regular export (src/exporters/beamng.export_level) into it: terrain, roads, bridges, water,
   foliage, roadside objects.
3. Resolve everything the exported objects use through the asset catalog and write the definitions the
   level needs: TerrainMaterials (+ a TerrainMaterialTextureSet), Materials of decals, MeshRoads and
   shapes that live in other levels or mods, and forest item datablocks. Game and mod assets are
   referenced by their original paths (never copied); the project's own assets/ folder is copied into
   art/terrano/ and its terrano_project/ paths are rewritten. Mods the level depends on are reported.
4. Optionally zip it as a mod (levels/<id>/...).
"""
import copy
import json
import os
import re
import shutil
import uuid
import zipfile
from dataclasses import dataclass, field

import numpy as np

from src.assets.vfs import PROJECT_PREFIX, norm

DEPS_DIR = "art/terrano_deps"        # imported material definitions
PROJECT_DIR = "art/terrano"          # copied project assets
DEFAULT_TEXTURE_SET = {"baseTexSize": [1024, 1024], "detailTexSize": [1024, 1024], "macroTexSize": [1024, 1024]}
# Terrain "base" textures are each level's own far-distance maps (a picture of that level's whole terrain,
# sized to it), so new levels generate theirs: one flat colour per material, all at BASE_TEX_PX (the
# engine packs every material's maps into one array and rejects mismatched sizes).
BASE_TEX_DIR = "art/terrains/terrano_base"
BASE_TEX_PX = 512
TERRAIN_SLOTS = ("baseColor", "normal", "roughness", "ao", "height")

SKY_PRESETS = {
    # name: (sun azimuth, sun elevation, time of day, fog density, cloud coverage)
    "Midday": (200.0, 60.0, 0.0, 0.00012, 0.25),
    "Morning": (95.0, 18.0, 0.8, 0.0003, 0.2),
    "Afternoon": (245.0, 33.5, 0.15, 0.0002, 0.2),
    "Evening": (285.0, 8.0, 0.24, 0.0004, 0.35),
}


def slugify(text):
    s = re.sub(r"[^a-z0-9_]+", "_", str(text).strip().lower()).strip("_")
    return s or "terrano_level"


@dataclass
class NewLevelOptions:
    level_id: str
    title: str = ""
    description: str = ""
    authors: str = ""
    levels_dir: str = ""                 # parent folder; the level goes into <levels_dir>/<level_id>
    zip_path: str = ""                   # optional mod zip (levels/<id>/...) to write as well
    sky: str = "Afternoon"
    spawn: tuple = None                  # world (x, z) or None = automatic
    overwrite: bool = False
    project_dir: str = None              # for copying <project>/assets
    color_map: bool = True               # terrain-wide base colour map with variation (else flat per material)
    credit: bool = True                  # "Made with Terrano" in the description and on the base colour map
    media: object = None                 # core.level_media.LevelMedia: hand-picked pictures and spawn points
    warnings: list = field(default_factory=list)
    dependencies: dict = field(default_factory=dict)   # mod label -> [asset names]


def _pid():
    return str(uuid.uuid4())


def _write_ndjson(path, objects):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        for o in objects:
            f.write(json.dumps(o, separators=(",", ":")) + "\n")


# ---------------------------------------------------------------------------
# Skeleton
# ---------------------------------------------------------------------------

def _sky_objects(preset):
    az, el, tod, fog, clouds = SKY_PRESETS.get(preset, SKY_PRESETS["Afternoon"])
    return [
        {"name": "theLevelInfo", "class": "LevelInfo", "persistentId": _pid(), "__parent": "sky_and_sun",
         "canvasClearColor": "black", "enabled": "1", "fogAtmosphereHeight": 1000,
         "fogColor": [0.741176009, 0.815685987, 0.925490022, 1], "fogDensity": fog,
         "globalEnviromentMap": "BNG_Sky_02_cubemap", "gravity": -9.81000042, "visibleDistance": 8000},
        {"name": "sunsky", "class": "ScatterSky", "persistentId": _pid(), "__parent": "sky_and_sun",
         "position": [0, 0, 100], "ambientScale": [1, 0.894117653, 0.78039217, 1],
         "ambientScaleGradientFile": "art/sky_gradients/default/gradient_ambient.png", "azimuth": az,
         "colorize": [0.215686277, 0.349019617, 0.603921592, 1],
         "colorizeGradientFile": "art/sky_gradients/default/gradient_colorize.png", "elevation": el,
         "flareScale": 5, "flareType": "BNG_Sunflare_3", "fogScale": [0.396078438, 0.666666687, 1, 1],
         "fogScaleGradientFile": "art/sky_gradients/default/gradient_fog.png", "mieScattering": 0.0003,
         "moonMat": "Moon_Glow_Mat", "nightCubemap": "nightCubemap",
         "nightFogGradientFile": "art/sky_gradients/default/gradient_fog.png",
         "nightGradientFile": "art/sky_gradients/default/gradient_ambient.png", "skyBrightness": 40,
         "sunScale": [0.996078432, 0.831372559, 0.729411781, 1],
         "sunScaleGradientFile": "art/sky_gradients/default/gradient_sunscale.png", "useNightCubemap": True},
        {"name": "tod", "class": "TimeOfDay", "persistentId": _pid(), "__parent": "sky_and_sun",
         "position": [0, 0, 100], "axisTilt": -20, "play": False, "startTime": tod, "time": tod},
        {"name": "clouds", "class": "CloudLayer", "persistentId": _pid(), "__parent": "sky_and_sun",
         "position": [0, 0, 0], "baseColor": [0.996, 0.996, 0.996, 0.996], "coverage": clouds,
         "exposure": 1.5, "height": 7, "texture": "art/skies/clouds/clouds_normal_displacement.png",
         "windSpeed": 0.03},
    ]


def write_skeleton(level_dir, opts, size, spawn_xyz, spawn_rot, centre_z, spawns=None):
    """`spawns` = [(object name, beam xyz, rotation matrix)]; default one `spawn_default` at spawn_xyz."""
    main = os.path.join(level_dir, "main")
    mg = os.path.join(main, "MissionGroup")
    _write_ndjson(os.path.join(main, "items.level.json"),
                  [{"name": "MissionGroup", "class": "SimGroup", "persistentId": _pid(), "enabled": "1"}])
    _write_ndjson(os.path.join(mg, "items.level.json"), [
        {"name": "level_objects", "class": "SimGroup", "persistentId": _pid(), "__parent": "MissionGroup"},
        {"name": "CameraBookmarks", "class": "SimGroup", "persistentId": _pid(), "__parent": "MissionGroup"},
        {"name": "PlayerDropPoints", "class": "SimGroup", "persistentId": _pid(), "__parent": "MissionGroup",
         "enabled": "1"},
        {"name": "AIWaypointsGroup", "class": "SimGroup", "persistentId": _pid(), "__parent": "MissionGroup"},
        {"name": "AIDecalWaypointsGroup", "class": "SimGroup", "persistentId": _pid(), "__parent": "MissionGroup"},
    ])
    lo = os.path.join(mg, "level_objects")
    _write_ndjson(os.path.join(lo, "items.level.json"), [
        {"name": g, "class": "SimGroup", "persistentId": _pid(), "__parent": "level_objects"}
        for g in ("terrain", "vegetation", "Water", "sky_and_sun")])
    _write_ndjson(os.path.join(lo, "sky_and_sun", "items.level.json"), _sky_objects(opts.sky))
    _write_ndjson(os.path.join(lo, "vegetation", "items.level.json"), [
        {"name": "theForest", "class": "Forest", "persistentId": _pid(), "__parent": "vegetation"},
        # Like the stock levels whose trees sway (east_coast_usa, italy, small_island): they all store
        # hasMount "0" and a strength; template's bare emitter (defaults only) left forests still.
        {"name": "forest_wind", "class": "ForestWindEmitter", "persistentId": _pid(), "__parent": "vegetation",
         "position": [size / 2, size / 2, centre_z + 50], "hasMount": "0", "strength": 0.4,
         "gustYawFrequency": 0.1, "windEnabled": True},
    ])
    for g in ("terrain", "Water"):
        _write_ndjson(os.path.join(lo, g, "items.level.json"), [])
    spawns = spawns or [("spawn_default", spawn_xyz, spawn_rot)]
    _write_ndjson(os.path.join(mg, "PlayerDropPoints", "items.level.json"), [
        {"name": name, "class": "SpawnSphere", "persistentId": _pid(), "__parent": "PlayerDropPoints",
         "position": [round(float(v), 4) for v in xyz], "autoplaceOnSpawn": "0",
         "dataBlock": "SpawnSphereMarker", "enabled": "1", "homingCount": "0", "indoorWeight": "1",
         "isAIControlled": "0", "lockCount": "0", "outdoorWeight": "1", "radius": 5,
         "rotationMatrix": [round(float(v), 6) for v in rot], "sphereWeight": "1"} for name, xyz, rot in spawns])
    cam_h = centre_z + size * 0.35
    _write_ndjson(os.path.join(mg, "CameraBookmarks", "items.level.json"), [
        {"name": "overview", "internalName": "Overview", "class": "CameraBookmark", "persistentId": _pid(),
         "__parent": "CameraBookmarks", "position": [size / 2, -size * 0.1, cam_h],
         "dataBlock": "CameraBookmarkMarker", "isAIControlled": "0",
         "rotationMatrix": [1, 0, 0, 0, 0.819, -0.574, 0, 0.574, 0.819]}])
    for g in ("AIWaypointsGroup", "AIDecalWaypointsGroup"):
        _write_ndjson(os.path.join(mg, g, "items.level.json"), [])


def choose_spawn(road_entities, heightmap, size, spawn=None, heading=None):
    """(beam xyz, rotation matrix rows) for the spawn: a given world (x, z) (facing `heading`, degrees
    clockwise from north, when given; on a road surface it takes the road's height, so it works on
    bridge decks), the middle of the longest A road (else any road), or the map centre."""
    from src.core.foliage import bilinear_heights
    hm = np.asarray(heightmap, np.float32)
    direction = np.array([0.0, 1.0])
    if spawn is not None:
        xz = np.array([spawn], np.float64)
        h = float(bilinear_heights(hm, xz, size)[0]) + 1.0
        best = None
        for e in road_entities:
            net = getattr(e, "network", None)
            if net is None:
                continue
            for r in net.roads:
                if len(r.points) < 2 or r.heights is None:
                    continue
                d = np.hypot(*(r.points - xz[0]).T)
                i = int(np.argmin(d))
                hw = float(getattr(r, "width", None) or 6.0) / 2
                if d[i] <= hw + 0.5 and (best is None or d[i] < best[0]):
                    best = (d[i], float(r.heights[i]) + 0.8)
        if best is not None:
            h = best[1]
        if heading is not None:
            a = np.radians(float(heading))
            direction = np.array([np.sin(a), np.cos(a)])
    else:
        from src.core.roads import class_rank
        # Not on a highway's centreline (the median barrier) nor on a ramp: the best ordinary road
        roads = [r for e in road_entities for r in e.network.roads if len(r.points) > 4
                 and r.cls != "A+" and r.kind == "road"] or \
                [r for e in road_entities for r in e.network.roads if len(r.points) > 4]
        roads.sort(key=lambda r: (class_rank(r.cls), -r.length()))
        # On the main street of the largest town, when the roads were built around settlements
        sites = [s for e in road_entities if hasattr(e, "preceding_settlements")
                 for s in e.preceding_settlements() if s.kind in ("Town", "Village", "Hamlet")]
        town = max(sites, key=lambda s: ({"Town": 2, "Village": 1}.get(s.kind, 0), s.radius), default=None)
        at = None
        if town is not None:
            c = np.asarray(town.center, np.float64)
            near = [(float(np.min(np.hypot(*(r.points - c).T))), r) for r in roads if r.cls == town.cls]
            if near and min(near, key=lambda x: x[0])[0] < town.radius:
                r = min(near, key=lambda x: x[0])[1]
                at = int(np.argmin(np.hypot(*(r.points - c).T)))
                roads = [r] + [q for q in roads if q is not r]
        if roads:
            r = roads[0]
            i = len(r.points) // 2 if at is None else at
            bridged = any(a <= i <= b for a, b in r.bridges)
            if bridged:     # avoid spawning on a bridge deck
                free = [k for k in range(len(r.points)) if not any(a <= k <= b for a, b in r.bridges)]
                i = min(free, key=lambda k: abs(k - i)) if free else i
            xz = r.points[i:i + 1].astype(np.float64)
            d = r.points[min(i + 1, len(r.points) - 1)] - r.points[max(i - 1, 0)]
            if np.linalg.norm(d) > 1e-6:
                direction = d / np.linalg.norm(d)
            h = float(r.heights[i]) + 0.8
        else:
            xz = np.zeros((1, 2))
            h = float(bilinear_heights(hm, xz, size)[0]) + 1.0
    beam = [float(xz[0, 0]) + size / 2, float(xz[0, 1]) + size / 2, h]
    dx, dy = float(direction[0]), float(direction[1])
    # Rows are the local axes in world space: X (right), Y (forward), Z (up)
    rot = [dy, -dx, 0.0, dx, dy, 0.0, 0.0, 0.0, 1.0]
    return beam, rot


def resolve_spawns(media, road_entities, heightmap, size, water_entities=(), warnings=None):
    """[(object name, title, beam xyz, rotation, Spawn)] for the hand-placed spawns of `media`
    (core.level_media.LevelMedia), heights from the terrain as exported; [] without any."""
    from src.core.level_media import spawn_object_names
    spawns = list(getattr(media, "spawns", None) or [])
    if not spawns:
        return []
    hm = np.asarray(heightmap, np.float32)
    n = hm.shape[0]
    wet = None
    try:
        from src.core.water import merge_water
        _lv, wet = merge_water(list(water_entities), n)
    except Exception:
        wet = None
    out = []
    for name, sp in zip(spawn_object_names(spawns), spawns):
        x = min(max(float(sp.x), 0.0), size)
        y = min(max(float(sp.y), 0.0), size)
        if warnings is not None and (x != float(sp.x) or y != float(sp.y)):
            warnings.append(f"Spawn point '{sp.name}' was outside the map; moved to its edge.")
        xyz, rot = choose_spawn(road_entities, hm, size, spawn=(x - size / 2, y - size / 2), heading=sp.heading)
        if wet is not None and warnings is not None:
            ix = int(round(x / size * (n - 1)))
            iy = int(round(y / size * (n - 1)))
            if wet[min(max(iy, 0), n - 1), min(max(ix, 0), n - 1)]:
                warnings.append(f"Spawn point '{sp.name}' is in water.")
        out.append((name, sp.name, xyz, rot, sp))
    return out


# ---------------------------------------------------------------------------
# Dependency resolution
# ---------------------------------------------------------------------------

def _absolutize(obj, src_vpath):
    """Copy of a material/datablock with relative texture paths made absolute (/levels/...)."""
    base = os.path.dirname(src_vpath.replace("\\", "/"))

    def fix(v):
        if not isinstance(v, str) or not v or "/" not in v and "." not in v:
            return v
        if v.startswith("/") or v.lower().startswith(("levels/", "art/", "assets/", "core/", PROJECT_PREFIX)):
            return v
        if os.path.splitext(v)[1].lower() in (".dds", ".png", ".jpg", ".jpeg", ".tga", ".dae"):
            return "/" + os.path.normpath(os.path.join(base, v)).replace("\\", "/").lstrip("/")
        return v

    def visit(o):
        if isinstance(o, dict):
            return {k: (visit(v) if isinstance(v, (dict, list)) else
                        fix(v) if (k.endswith(("Map", "Tex", "Texture", "File")) or k in ("texture",)) else v)
                    for k, v in o.items()}
        if isinstance(o, list):
            return [visit(v) for v in o]
        return o
    return visit(copy.deepcopy(obj))


def _texture_paths(obj):
    out = []

    def visit(o, key=""):
        if isinstance(o, dict):
            for k, v in o.items():
                visit(v, k)
        elif isinstance(o, list):
            for v in o:
                visit(v, key)
        elif isinstance(o, str) and key.endswith(("Map", "Tex")) and o:
            out.append(o)
    visit(obj)
    return out


class _Resolver:
    def __init__(self, catalog, level_id, opts):
        self.cat = catalog
        self.level = level_id.lower()
        self.opts = opts
        self.materials = {}         # key -> def (shape/decal materials from other levels)
        self.terrain = {}           # key -> def
        self.terrain_levels = set()
        self.forest = {}            # name -> def
        self.missing = {"terrain material": set(), "material": set(), "forest item": set(), "shape": set(),
                        "texture": set()}
        self._shapes_done = set()

    def _dep(self, asset, what):
        if asset is not None and asset.source is not None and asset.source.kind == "mod":
            self.opts.dependencies.setdefault(asset.source.label, set()).add(what)

    def _check_textures(self, obj, owner):
        for t in _texture_paths(obj):
            if t.lower().startswith(("/" + PROJECT_PREFIX, PROJECT_PREFIX)):
                continue
            src = self.cat.vfs.source_of(t)
            if src is None:
                self.missing["texture"].add(f"{t} ({owner})")
            elif src.kind == "mod":
                self.opts.dependencies.setdefault(src.label, set()).add(owner)

    def _find(self, kind, name, prefer_level=None):
        """
        catalog.find, ignoring definitions from an installed copy of the level being created (an
        earlier export of it, as a mod or user level): they are stale and are about to be replaced,
        and taking them would make the new level depend on its old self.
        """
        cands = [a for a in self.cat.candidates(kind, name)
                 if not (a.level == self.level and a.source is not None and a.source.kind != "project")]
        if not cands:
            return self.cat.builtin(kind, name)
        prefer = prefer_level if prefer_level and prefer_level != self.level else None
        return min(cands, key=lambda a: self.cat.rank(a, prefer))

    def _foreign(self, asset):
        """Defined outside this level and outside the always-loaded common content."""
        return asset.level is not None and asset.level != self.level and asset.source.kind != "project"

    def terrain_material(self, name):
        a = self._find("terrain_material", name)
        if a is None:
            self.missing["terrain material"].add(name)
            return
        self._dep(a, name)
        obj = self.cat.definition(a)
        if obj is None:
            self.missing["terrain material"].add(name)
            return
        obj = _absolutize(obj, a.vpath)
        obj.setdefault("internalName", name)
        key = a.meta.get("key") or name
        self.terrain[key] = obj
        self.terrain_levels.add(a.level)
        self._check_textures(obj, name)

    def material(self, name, prefer_level=None, own=False):
        """
        own: a material referenced by a level object (DecalRoad, MeshRoad, GroundCover). Those are
        always copied, common ones included, so _namespace can give them the level's own name: the
        game-wide name may be taken over by any installed mod level (several mods ship broken
        'm_line_white' / 'AsphaltRoad_variation_two_way' definitions).
        """
        a = self._find("material", name, prefer_level)
        if a is None:
            self.missing["material"].add(name)
            return
        if a.meta.get("builtin"):
            return
        self._dep(a, name)
        if not own and not self._foreign(a):
            return
        obj = self.cat.definition(a)
        if obj is None:
            self.missing["material"].add(name)
            return
        obj = _absolutize(obj, a.vpath)
        if own:
            obj = dict(obj, name=name)          # objects reference it by this name (it may match by mapTo)
            self.materials[name] = obj
        else:
            self.materials[a.meta.get("key") or a.name] = obj
        self._check_textures(obj, name)

    def shape(self, path, owner=None):
        key = norm(path)
        if key in self._shapes_done:
            return
        self._shapes_done.add(key)
        if key.startswith(PROJECT_PREFIX):
            self._project_shape_textures(path)
            return
        sh = self.cat.shape(path)
        if sh is None:
            self.missing["shape"].add(path)
            return
        self._dep(sh, owner or os.path.basename(path))
        if not sh.meta.get("dae"):
            if self._foreign(sh):
                self.opts.warnings.append(f"{path} has no .dae next to its .cdae, so its materials could not be "
                                          "listed; if they are defined in its own level they may be missing.")
            return
        from src.assets.collada import material_names
        dae = sh.vpath if sh.vpath.lower().endswith(".dae") else sh.vpath.rsplit(".", 1)[0] + ".dae"
        try:
            names = material_names(self.cat.vfs.read(dae))
        except Exception:
            names = []
        for m in names:
            self.material(m, sh.level)

    def _project_shape_textures(self, path):
        """Project shapes (and their materials) are copied with the project's assets, but their textures
        may live in a mod (Tree Editor slots using a library material): report it like other textures."""
        from src.assets.collada import material_names
        try:
            names = material_names(self.cat.vfs.read(norm(path)))
        except Exception:
            return
        for m in names:
            a = self._find("material", m)
            if a is not None and a.source is not None and a.source.kind == "project":
                obj = self.cat.definition(a)
                if obj is not None:
                    self._check_textures(obj, m)

    def forest_item(self, name):
        a = self._find("forest_item", name)
        if a is None:
            self.missing["forest item"].add(name)
            return
        self._dep(a, name)
        shape = a.meta.get("shape", "")
        # Forest datablocks are only loaded from the level's own art/forest, so everything not defined
        # by this level is written into it (common content included)
        if a.source.kind != "project" and a.level != self.level:
            obj = self.cat.definition(a)
            if obj is not None:
                obj = _absolutize(obj, a.vpath)
                obj.setdefault("internalName", name)
                obj.setdefault("name", name)
                self.forest[name] = obj
        elif a.source.kind == "project":
            obj = self.cat.definition(a)
            if obj is not None:
                self.forest[name] = copy.deepcopy(obj)
        if shape:
            self.shape(shape, name)


def _namespace(level_dir, level_id, res, objs, group_file, terrain_name, decal_data=None):
    """
    Give the definitions this level writes names of its own: '<level>_<name>' for terrain materials
    and for the copied road / bridge / grass materials, and fresh persistentIds for every copied
    definition. BeamNG loads the materials of every installed mod level at startup into one global
    namespace and keeps the first definition of a name (or persistentId), so a level reusing
    'Grass' or 'AsphaltRoad_variation_two_way' silently gets another level's version, which may
    point at textures that don't exist. Rewrites the .ter, .terrain.json, mission objects and
    `decal_data` (DecalData definitions, in place) to match. Returns {old terrain material name: new}.
    Shape materials keep their names (models bind them by name).
    """
    from src.exporters.beamng import read_ter, write_ter
    prefix = f"{level_id}_"
    tmap = {}
    terrain = {}
    for key, obj in res.terrain.items():
        old = str(obj.get("internalName") or key)
        new = old if old.startswith(prefix) else prefix + old
        tmap[old] = new
        obj = dict(obj, internalName=new, name=new, persistentId=_pid())
        terrain[new] = obj
    res.terrain = terrain
    lower = {k.lower(): v for k, v in tmap.items()}

    # Materials referenced by level objects (not by models) get level names
    used = set()
    for o in objs:
        cls = o.get("class")
        if cls in ("DecalRoad", "GroundCover") and o.get("material"):
            used.add(o["material"])
        elif cls == "MeshRoad":
            used.update(o.get(k) for k in ("topMaterial", "bottomMaterial", "sideMaterial") if o.get(k))
    for obj in (decal_data or {}).values():         # DecalData (main.decals.json instances)
        if isinstance(obj, dict) and obj.get("material"):
            used.add(obj["material"])
    mmap = {}
    materials = {}
    for key, obj in res.materials.items():
        name = str(obj.get("name") or key)
        if name in used:
            new = prefix + name
            mmap[name] = new
            obj = dict(obj, name=new, mapTo=new, persistentId=_pid())
            materials[new] = obj
        else:
            materials[key] = dict(obj, persistentId=_pid()) if "persistentId" in obj else obj
    res.materials = materials
    for k, obj in list(res.forest.items()):
        if "persistentId" in obj:
            res.forest[k] = dict(obj, persistentId=_pid())

    # Rewrite what references them
    for obj in (decal_data or {}).values():
        if isinstance(obj, dict) and obj.get("material") in mmap:
            obj["material"] = mmap[obj["material"]]
    for o in objs:
        cls = o.get("class")
        for k in ("material", "topMaterial", "bottomMaterial", "sideMaterial"):
            if o.get(k) in mmap:
                o[k] = mmap[o[k]]
        if cls == "GroundCover":
            for t in o.get("Types") or []:
                if isinstance(t, dict) and t.get("layer"):
                    t["layer"] = lower.get(str(t["layer"]).lower(), t["layer"])
    with open(group_file, "w", encoding="utf-8", newline="\n") as f:
        for o in objs:
            f.write(json.dumps(o, separators=(",", ":")) + "\n")
    ter = os.path.join(level_dir, f"{terrain_name}.ter")
    if os.path.exists(ter) and tmap:
        t = read_ter(ter)
        write_ter(ter, t["heights"], t["layers"], [tmap.get(n, n) for n in t["materials"]])
        meta = os.path.join(level_dir, f"{terrain_name}.terrain.json")
        with open(meta, encoding="utf-8") as f:
            data = json.load(f)
        data["materials"] = [tmap.get(n, n) for n in data.get("materials", [])]
        with open(meta, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    return tmap


def _image_size(vfs, path):
    """Pixel size of a texture (header only), or None."""
    import io
    from PIL import Image
    try:
        with Image.open(io.BytesIO(vfs.read(path.lstrip("/")))) as im:
            return tuple(im.size)
    except Exception:
        return None


def _shared_base_maps(catalog, levels):
    """{(level, base map file name lower): number of that level's terrain materials using it}."""
    counts = {}
    for a in catalog.query(["terrain_material"]):
        if a.level in levels:
            obj = catalog.definition(a) or {}
            b = obj.get("baseColorBaseTex")
            if isinstance(b, str) and b:
                key = (a.level, os.path.basename(b).lower())
                counts[key] = counts.get(key, 0) + 1
    return counts


def ground_layer_colors(ground_entities, rename=None):
    """{terrain material: (r, g, b) 0..1}: Ground Cover layers' preview colours (first layer wins);
    `rename` maps material names (the level's namespaced names)."""
    from src.core.ground_cover import parse_color
    out = {}
    for ent in ground_entities:
        for lp in ent.layer_params() if hasattr(ent, "layer_params") else ():
            if lp.enabled and lp.material:
                name = (rename or {}).get(lp.material, lp.material)
                out.setdefault(name, tuple(parse_color(lp.color, None) or ()) or None)
    return {k: v for k, v in out.items() if v}


# Brightest base colour channel for organic soils (by groundmodel): their own textures average out
# bright orange-brown, which reads as yellow under the sun next to grass.
ORGANIC_MAX_VALUE = {"FOREST_FLOOR": 0.33, "MUD": 0.30, "LEAVES": 0.33}


def material_base_colors(catalog, terrain_defs, layer_colors=None, source_levels=None, skip_prefix=None):
    """
    {material name lower: (rgb 0..255, roughness 0..1)}: the colour and roughness each terrain
    material shows in game, used for the generated base maps and by the Real preview.

    In BeamNG's terrain shader the colour comes from the base map (detail maps are neutral grey
    overlays), so the colour is the average of the material's own base map. Levels like italy share
    one photographic base map between all materials; there the Ground Cover layer's preview colour
    (layer_colors: material -> (r, g, b) 0..1) is used when the material is painted by a layer.
    Textures under `skip_prefix` (the level being written) are ignored.
    """
    from src.assets.textures import average_color
    from src.assets.vfs import level_of
    layer_colors = {str(k).lower(): v for k, v in (layer_colors or {}).items()}
    shared = _shared_base_maps(catalog, set(source_levels or ())) if source_levels else {}

    def avg(tex):
        if isinstance(tex, str) and tex and not (skip_prefix and tex.startswith(skip_prefix)):
            return average_color(catalog.vfs, tex.lstrip("/"))
        return None

    out = {}
    for key, obj in terrain_defs.items():
        name = str(obj.get("internalName") or key)
        base = obj.get("baseColorBaseTex")
        own = avg(base)
        is_shared = False
        if isinstance(base, str) and base:
            lv = level_of(norm(base))
            is_shared = shared.get((lv, os.path.basename(base).lower()), 0) >= 3   # a whole-level map
        layer = layer_colors.get(name.lower())
        if own is not None and not is_shared:
            col = own
        elif layer is not None:
            col = layer
            if own is not None:     # the layer's hue at the level map's brightness (game-like values)
                lum = lambda c: 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]  # noqa: E731
                k = lum(own) / max(lum(layer), 1e-6)
                col = tuple(min(1.0, c * k) for c in layer[:3])
        else:
            col = own or avg(obj.get("baseColorDetailTex"))
        rgb = tuple(int(round(c * 255)) for c in (col or (0.42, 0.40, 0.33, 1.0))[:3])
        cap = ORGANIC_MAX_VALUE.get(str(obj.get("groundmodelName") or "").upper())
        if cap is not None and max(rgb) > cap * 255:   # leaf litter and mud are dark, not orange
            k = cap * 255 / max(rgb)
            rgb = tuple(int(round(c * k)) for c in rgb)
        rough = None
        tex = obj.get("roughnessBaseTex") if avg(obj.get("roughnessBaseTex")) is not None else obj.get("roughnessDetailTex")
        rc = avg(tex)
        if rc:
            rough = rc[0]
        out[name.lower()] = (rgb, rough if rough is not None else 0.8)
    return out


def _terrain_textures(catalog, level_dir, level_id, terrain_defs, terrain_size, warnings, layer_colors=None,
                      source_levels=None, ter=None, heightmap=None, color_map=True, squares=None, credit=False):
    """
    Make the terrain materials loadable together: write the level's base textures and point every
    *BaseTex at them, then check that detail and macro maps share one size. Returns the
    TerrainMaterialTextureSet sizes.

    `*BaseTexSize` is in terrain squares, not metres: every stock level sets it to its .ter size
    (derby: 2048 for 614 m, johnson_valley: 4096 for 3072 m). `squares` is that size; metres there
    stretched the map by 1 / squareSize from the terrain's corner (roads and forest floor painted
    hundreds of metres beside the real ones, the wrong colours under the roads).

    With `ter` (read_ter() of the exported terrain) and color_map, every material shares terrain-wide
    colour and roughness maps painted from the layer map with natural variation, like stock levels
    (src/exporters/terrain_maps.py). Otherwise each material gets one flat colour, BASE_TEX_PX square.
    Colours: material_base_colors(). `credit` paints core/watermark.stamp_credit into the colour map.
    """
    from PIL import Image
    out_dir = os.path.join(level_dir, *BASE_TEX_DIR.split("/"))
    os.makedirs(out_dir, exist_ok=True)
    vpath = f"/levels/{level_id}/{BASE_TEX_DIR}"
    from src.exporters.terrain_maps import base_map_px, terrain_base_maps, paved_materials
    whole = bool(color_map and ter is not None and len(ter.get("materials") or ()))
    px = base_map_px(ter["size"]) if whole else BASE_TEX_PX

    def solid(name, color, mode="RGB"):
        path = os.path.join(out_dir, name)
        if not os.path.exists(path):
            Image.new(mode, (px, px), color).save(path)
        return f"{vpath}/{name}"

    # Every base map of the set must have the same size, flat ones included
    flat = {"normal": solid("flat_nm.png", (128, 128, 255)), "ao": solid("flat_ao.png", 255, "L"),
            "height": solid("flat_h.png", 128, "L")}
    # material name lower -> (rgb 0..255, roughness 0..1)
    picked = material_base_colors(catalog, terrain_defs, layer_colors, source_levels,
                                  skip_prefix=f"/levels/{level_id}/")
    sizes = {"detail": {}, "macro": {}}
    for key, obj in terrain_defs.items():
        name = str(obj.get("internalName") or key)
        safe = re.sub(r"[^a-z0-9_]+", "_", name.lower()).strip("_") or "material"
        rgb, rough = picked[name.lower()]
        if not whole:
            obj["baseColorBaseTex"] = solid(f"{safe}_b.png", rgb)
            obj["roughnessBaseTex"] = solid(f"{safe}_r.png", int(round(rough * 255)), "L")
        for slot, path in flat.items():
            obj[f"{slot}BaseTex"] = path
        for slot in TERRAIN_SLOTS:
            obj[f"{slot}BaseTexSize"] = float(squares or terrain_size)
        for kind, suffix in (("detail", "DetailTex"), ("macro", "MacroTex")):
            for slot in TERRAIN_SLOTS:
                tex = obj.get(slot + suffix)
                if isinstance(tex, str) and tex and not tex.lower().startswith(("/" + PROJECT_PREFIX, PROJECT_PREFIX)):
                    size = _image_size(catalog.vfs, tex)
                    if size:
                        sizes[kind].setdefault(size, set()).add(name)
    if whole:
        default = ((107, 102, 84), 0.8)
        mats = [picked.get(str(m).lower(), default) for m in ter["materials"]]
        gms = {str(obj.get("internalName") or key): obj.get("groundmodelName") for key, obj in terrain_defs.items()}
        paved = paved_materials(ter["materials"], gms)
        b, r = terrain_base_maps(ter["layers"], [c for c, _ in mats], [k for _, k in mats], terrain_size,
                                 heightmap=heightmap, px=px, paved=paved)
        from src.core.watermark import png_info, stamp_credit
        if credit:
            # the base map is the .ter grid flipped (row 0 = north); keep the credit off paved ground
            b, _box = stamp_credit(b, terrain_size, np.isin(ter["layers"], paved)[::-1])
        b.save(os.path.join(out_dir, "terrain_base_b.png"), pnginfo=png_info())
        r.save(os.path.join(out_dir, "terrain_base_r.png"), pnginfo=png_info())
        for obj in terrain_defs.values():
            obj["baseColorBaseTex"] = f"{vpath}/terrain_base_b.png"
            obj["roughnessBaseTex"] = f"{vpath}/terrain_base_r.png"
    tset = {"baseTexSize": [px, px]}
    for kind in ("detail", "macro"):
        found = sizes[kind]
        if not found:
            tset[f"{kind}TexSize"] = list(DEFAULT_TEXTURE_SET[f"{kind}TexSize"])
            continue
        best = max(found, key=lambda k: len(found[k]))
        tset[f"{kind}TexSize"] = list(best)
        odd = sorted(set().union(*(v for k, v in found.items() if k != best)))
        if odd:
            warnings.append(f"Terrain {kind} textures of {', '.join(odd)} are not {best[0]}x{best[1]} like the "
                            "others; BeamNG needs one size per texture kind, so those materials may render "
                            "untextured. Pick terrain materials whose textures match, or resize them.")
    return tset


def _rewrite_project_paths(level_dir, level_id):
    """terrano_project/... -> /levels/<id>/art/terrano/... in every JSON file written into the level."""
    target = f"/levels/{level_id}/{PROJECT_DIR}/"
    pat = re.compile(r"/?" + re.escape(PROJECT_PREFIX), re.I)
    for root, _dirs, files in os.walk(level_dir):
        for f in files:
            if not f.endswith(".json"):
                continue
            p = os.path.join(root, f)
            try:
                with open(p, encoding="utf-8") as fh:
                    text = fh.read()
            except (OSError, UnicodeDecodeError):
                continue
            if PROJECT_PREFIX in text.lower():
                with open(p, "w", encoding="utf-8", newline="\n") as fh:
                    fh.write(pat.sub(target, text))


def _only_terrain_materials(path):
    try:
        with open(path, encoding="utf-8-sig") as fh:
            data = json.load(fh)
        classes = {o.get("class") for o in data.values() if isinstance(o, dict)}
        return bool(classes) and classes <= {"TerrainMaterial", "TerrainMaterialTextureSet"}
    except (OSError, ValueError, AttributeError):
        return False


def _copy_project_assets(project_dir, level_dir, merged_elsewhere=True):
    src = os.path.join(project_dir, "assets") if project_dir else None
    if not src or not os.path.isdir(src):
        return 0
    dst = os.path.join(level_dir, *PROJECT_DIR.split("/"))
    n = 0
    for root, dirs, files in os.walk(src):
        dirs[:] = [d for d in dirs if not d.startswith(".") and
                   not (root == src and d == "trees")]     # tree definitions (sources of shapes/terrano_trees)
        for f in files:
            if f.lower() == "manageditemdata.json":       # merged into art/forest/managedItemData.json
                continue
            if merged_elsewhere and f.lower().endswith("materials.json") and                     _only_terrain_materials(os.path.join(root, f)):
                continue                                    # merged into art/terrains/main.materials.json
            rel = os.path.relpath(os.path.join(root, f), src)
            out = os.path.join(dst, rel)
            os.makedirs(os.path.dirname(out), exist_ok=True)
            shutil.copy2(os.path.join(root, f), out)
            n += 1
    return n


def _is_project_tree(item):
    shape = str(item.get("shapeFile", "")).replace("\\", "/").lower() if isinstance(item, dict) else ""
    return "/shapes/terrano_trees/" in shape and (PROJECT_PREFIX in shape or f"/{PROJECT_DIR}/" in shape)


def install_project_assets(project_dir, level_dir):
    """Copy <project>/assets into a level (art/terrano/) and rewrite terrano_project/ paths; used by
    exports into existing levels too. Returns the number of files copied."""
    level_id = os.path.basename(os.path.normpath(level_dir))
    n = _copy_project_assets(project_dir, level_dir, merged_elsewhere=False)
    # Project forest items: add the ones the level doesn't define yet (never changes existing entries)
    items = {}
    for root, _dirs, files in os.walk(os.path.join(project_dir or "", "assets")):
        for f in files:
            if f.lower() == "manageditemdata.json":
                try:
                    with open(os.path.join(root, f), encoding="utf-8-sig") as fh:
                        items.update(json.load(fh))
                except (OSError, ValueError):
                    pass
    if items:
        path = os.path.join(level_dir, "art", "forest", "managedItemData.json")
        data = {}
        if os.path.exists(path):
            with open(path, encoding="utf-8-sig") as fh:
                data = json.load(fh)
        # Built project trees are ours: rebuilding one updates its entries (wind, radius, variants)
        added = {k: v for k, v in items.items() if k not in data or _is_project_tree(data[k])}
        if added:
            data.update(added)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2)
    if n or items:
        _rewrite_project_paths(level_dir, level_id)
    return n


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def _prefab_shapes(level_dir, level_id, filename, catalog):
    """Shapes used by a prefab (nested prefabs followed): the level's own prefab files are read from the
    new level folder, others from the asset library."""
    from src.assets.prefab import parse_prefab, flatten
    own = f"levels/{level_id}/".lower()

    def read(path):
        p = str(path).replace(chr(92), "/").lstrip("/")
        if p.lower().startswith(own):
            with open(os.path.join(level_dir, *p[len(own):].split("/")), encoding="utf-8-sig") as f:
                return f.read()
        return catalog.vfs.read(p).decode("utf-8-sig", errors="replace")
    try:
        objs = flatten(parse_prefab(read(filename)), read)
    except Exception:
        return []
    return sorted({o["shapeName"] for o in objs if o.get("shapeName")})


def _preview_images(level_dir, level_id, opts, catalog, hm, size, root, spawns, eo, entities, progress):
    """
    Write the level's preview images like stock levels (800x600 JPEGs) and return
    (info.json previews, {spawn object name: preview file}).

    `spawns` = [(object name, title, beam xyz, rotation, level_media.Spawn or None)]. Pictures come from
    `opts.media` (core.level_media.LevelMedia) where it has them: previews `<id>_preview<i>.jpg` in its
    order, each spawn's `<object name>_preview.jpg`; shots with a camera are re-rendered from it (unless
    re-rendering is off: then their stored image is used, as for imported images). Without hand-picked
    previews the Real preview renderer takes `<id>_preview0.jpg` (the road around the first spawn from
    above) and `<id>_preview1.jpg` (a bend elsewhere, when there are roads); a spawn without a picture
    gets an eye-height view at the spawn. Without OpenGL the stored images are still written and a
    top-down map stands in for missing previews.
    """
    from src.core.watermark import jpeg_comment
    from src.core.level_media import camera_from_dict
    roads, foliage, ground, water, roadside, buildings = entities
    media = opts.media
    custom = list(getattr(media, "previews", None) or [])
    stored, wanted = {}, {}         # file -> PIL image; file -> "aerial"/"bend"/Camera/("eye", xyz, dir)
    preview_files = []
    for i, shot in enumerate(custom):
        f = f"{level_id}_preview{i}.jpg"
        preview_files.append(f)
        img = media.image(shot)
        if img is not None:
            stored[f] = img
        if shot.renders():
            wanted[f] = camera_from_dict(shot.camera)
    if not custom:
        wanted[f"{level_id}_preview0.jpg"] = "spawn_aerial"
        wanted[f"{level_id}_preview1.jpg"] = "bend_aerial"
    spawn_files = {}
    for name, _title, xyz, rot, sp in spawns:
        f = f"{name}_preview.jpg"
        spawn_files[name] = f
        shot = getattr(sp, "shot", None)
        img = media.image(shot) if shot is not None and media is not None else None
        if img is not None:
            stored[f] = img
        if shot is not None and shot.renders():
            wanted[f] = camera_from_dict(shot.camera)
        elif shot is None:
            wanted[f] = ("eye", xyz, rot[3:5])

    rendered, note = {}, ""
    if wanted:
        try:
            from src.preview.scene import build_preview_scene
            from src.preview.snapshot import level_shots, render_shots, spawn_eye
            progress(0.0, "Building the preview scene")
            scene = build_preview_scene(hm, size, roads, foliage, ground, water, roadside, catalog=catalog,
                                        sky=opts.sky, base_material=eo.base_material, building_entities=buildings)
            cams = {}
            if any(isinstance(v, str) for v in wanted.values()):
                all_roads = [r for e in roads if getattr(e, "network", None) is not None for r in e.network.roads]
                # the highest class present: back roads are often unpaved (invisible on dirt), trails under canopy
                from src.core.roads import class_rank
                top = min((r.cls for r in all_roads), key=class_rank, default=None)
                lines = [r.points + size / 2 for r in all_roads if r.cls == top]
                first = spawns[0] if spawns else None
                auto = level_shots(scene, first[2] if first else None, first[3][3:5] if first else None, lines)
                for f, v in wanted.items():
                    if isinstance(v, str) and v in auto:
                        cams[f] = auto[v]
            for f, v in wanted.items():
                if isinstance(v, tuple):
                    cams[f] = spawn_eye(scene, v[1], v[2])
                elif not isinstance(v, str):
                    cams[f] = v
            images, complete = render_shots(scene, cams, catalog,
                                            progress=lambda fr, name: progress(0.1 + 0.9 * fr,
                                                                               f"Rendering {name}"))
            if not complete:
                opts.warnings.append("Preview images were taken before every model and texture had loaded.")
            rendered = images
        except Exception as e:          # a preview is nice to have, never a reason to fail
            note = f"Rendered preview images failed ({e}); "

    def write(f):
        img = rendered.get(f) or stored.get(f)
        if img is None:
            return False
        img.convert("RGB").save(os.path.join(level_dir, f), quality=92, comment=jpeg_comment())
        return True

    if custom:
        previews = [f for f in preview_files if write(f)]
    else:
        previews = [f for f in (f"{level_id}_preview0.jpg", f"{level_id}_preview1.jpg") if write(f)]
    spawn_previews = {name: f for name, f in spawn_files.items() if write(f)}
    if not previews:
        if root is None:
            opts.warnings.append(note + "no preview image written.")
        else:
            try:
                from src.core.preview import render_preview
                img = render_preview(root, hm, size, px=1024)
                name = f"{level_id}_preview0.jpg"
                img.convert("RGB").resize((800, 800)).save(os.path.join(level_dir, name), quality=90,
                                                           comment=jpeg_comment())
                opts.warnings.append(note + "wrote a top-down map instead.")
                previews = [name]
            except Exception as e:
                opts.warnings.append(f"{note}top-down preview failed too: {e}")
    elif note:
        opts.warnings.append(note + "only the stored pictures were written.")
    for name in spawn_files:
        if name not in spawn_previews and previews:
            spawn_previews[name] = previews[0]
    return previews, spawn_previews


def create_level(catalog, opts, heightmap, terrain_size, root=None, road_entities=(), export_options=None,
                 foliage_entities=(), ground_entities=(), water_entities=(), roadside_entities=(), progress=None,
                 building_entities=(), ambience_entities=()):
    """Build a new level. Returns (success, message, level_dir).

    progress(fraction 0..1, label) is called between stages (the content export reports 5-70%)."""
    from src.exporters.beamng import export_level, BeamNGExportOptions

    def step(frac, label):
        if progress is not None:
            progress(frac, label)

    level_id = slugify(opts.level_id)
    opts.level_id = level_id
    opts.warnings = []
    opts.dependencies = {}
    if not opts.levels_dir:
        return False, "No levels folder given.", None
    level_dir = os.path.join(opts.levels_dir, level_id)
    if os.path.exists(level_dir):
        if not opts.overwrite:
            return False, f"{level_dir} already exists.", None
        if not os.path.exists(os.path.join(level_dir, "info.json")):
            return False, f"{level_dir} exists and is not a level folder; not overwriting it.", None
        shutil.rmtree(level_dir)
    os.makedirs(level_dir)

    step(0.0, "Creating the level skeleton")
    size = float(terrain_size)
    hm = np.asarray(heightmap, np.float32)
    spawns = resolve_spawns(opts.media, road_entities, hm, size, water_entities, opts.warnings)
    if not spawns:
        xyz, rot = choose_spawn(road_entities, hm, size, opts.spawn)
        spawns = [("spawn_default", "Default", xyz, rot, None)]
    write_skeleton(level_dir, opts, size, spawns[0][2], spawns[0][3], float(np.median(hm)),
                   [(name, xyz, rot) for name, _t, xyz, rot, _s in spawns])
    with open(os.path.join(level_dir, "info.json"), "w", encoding="utf-8") as f:   # final one written below
        json.dump({"title": opts.title or level_id}, f)

    eo = export_options or BeamNGExportOptions()
    eo.catalog = catalog
    eo.texture_set = f"{level_id}TerrainMaterialTextureSet"
    eo.forest_mode = "replace"
    if progress is not None:
        eo.progress = lambda f, label: progress(0.05 + 0.65 * f, label)
    ok, msg, _files = export_level(level_dir, hm, size, road_entities, eo, foliage_entities, ground_entities,
                                   water_entities, roadside_entities, building_entities,
                                   ambience_entities=ambience_entities)
    if not ok:
        return False, msg, level_dir
    from src.exporters.beamng import DECAL_MATERIAL_WARNING
    opts.warnings += [w for w in eo.warnings if "own forest items were removed" not in w
                      and not w.startswith(DECAL_MATERIAL_WARNING)]      # the definitions are copied below

    # -- what did the export use? ------------------------------------------------------------------
    step(0.7, "Resolving asset definitions")
    res = _Resolver(catalog, level_id, opts)
    with open(os.path.join(level_dir, f"{eo.terrain_name}.terrain.json"), encoding="utf-8") as f:
        for m in json.load(f).get("materials", []):
            res.terrain_material(m)
    group = os.path.join(level_dir, "main", "MissionGroup", "terrano", "items.level.json")
    with open(group, encoding="utf-8") as f:
        objs = [json.loads(line) for line in f if line.strip()]
    see_through = []          # translucent (decal) deck materials
    for o in objs:
        cls = o.get("class")
        if cls == "DecalRoad" and o.get("material"):
            res.material(o["material"], own=True)
        elif cls == "MeshRoad":
            for k in ("topMaterial", "bottomMaterial", "sideMaterial"):
                if o.get(k):
                    res.material(o[k], own=True)
                    d = res.materials.get(o[k]) or {}
                    if d.get("translucent") and o[k] not in see_through:
                        see_through.append(o[k])
        elif cls == "TSStatic" and "/art/terrano/bridges/" in str(o.get("shapeName", "")):
            # bridge supports written by the export: not in the catalog, their materials are the decks'
            from src.assets.collada import material_names
            path = os.path.join(level_dir, *str(o["shapeName"]).split("/")[3:])
            try:
                with open(path, "rb") as f:
                    names = material_names(f.read())
            except OSError:
                names = []
            for m in names:
                res.material(m)
        elif cls == "TSStatic" and o.get("shapeName"):
            res.shape(o["shapeName"])
        elif cls == "Prefab" and o.get("filename"):
            for shape in _prefab_shapes(level_dir, level_id, o["filename"], catalog):
                res.shape(shape)
        elif cls == "GroundCover":
            if o.get("material"):
                res.material(o["material"], eo.grass_materials.get(o["material"]), own=True)
            for t in o.get("Types") or []:
                if isinstance(t, dict) and t.get("shapeFilename"):
                    res.shape(t["shapeFilename"])
    # Decal instance types (written by the export): their materials, like DecalRoads', get own names
    from src.exporters.road_details import level_decal_data
    decal_data = level_decal_data(level_dir)
    for name, obj in decal_data.items():
        if isinstance(obj, dict) and obj.get("material"):
            a = catalog.find("decal", obj.get("name") or name)
            res.material(obj["material"], a.level if a is not None else None, own=True)
    forest_dir = os.path.join(level_dir, "forest")
    if os.path.isdir(forest_dir):
        for f in os.listdir(forest_dir):
            if f.endswith(".forest4.json"):
                res.forest_item(f[: -len(".forest4.json")])

    # -- own names -------------------------------------------------------------------------------
    step(0.76, "Renaming materials into the level's namespace")
    tmap = _namespace(level_dir, level_id, res, objs, group, eo.terrain_name, decal_data)
    if decal_data:
        with open(os.path.join(level_dir, "art", "decals", "managedDecalData.json"), "w", encoding="utf-8") as f:
            json.dump(decal_data, f, indent=2)

    # -- write definitions -------------------------------------------------------------------------
    terrain_defs = dict(res.terrain)
    layer_colors = ground_layer_colors(ground_entities, tmap)
    step(0.8, "Generating terrain base textures")
    from src.exporters.beamng import read_ter
    ter_file = os.path.join(level_dir, f"{eo.terrain_name}.ter")
    ter = read_ter(ter_file) if opts.color_map and os.path.exists(ter_file) else None
    with open(os.path.join(level_dir, f"{eo.terrain_name}.terrain.json"), encoding="utf-8") as f:
        squares = int(json.load(f)["size"])
    tset = _terrain_textures(catalog, level_dir, level_id, terrain_defs, size, opts.warnings, layer_colors,
                             {l for l in res.terrain_levels if l}, ter=ter, heightmap=hm,
                             color_map=opts.color_map, squares=squares, credit=opts.credit)
    terrain_defs[eo.texture_set] = dict({"name": eo.texture_set, "class": "TerrainMaterialTextureSet",
                                         "persistentId": _pid()}, **tset)
    os.makedirs(os.path.join(level_dir, "art", "terrains"), exist_ok=True)
    with open(os.path.join(level_dir, "art", "terrains", "main.materials.json"), "w", encoding="utf-8") as f:
        json.dump(terrain_defs, f, indent=2)
    if res.materials:
        d = os.path.join(level_dir, *DEPS_DIR.split("/"))
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "main.materials.json"), "w", encoding="utf-8") as f:
            json.dump(res.materials, f, indent=2)
    if res.forest:
        d = os.path.join(level_dir, "art", "forest")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "managedItemData.json"), "w", encoding="utf-8") as f:
            json.dump(res.forest, f, indent=2)

    step(0.88, "Copying project assets")
    copied = _copy_project_assets(opts.project_dir, level_dir)
    _rewrite_project_paths(level_dir, level_id)

    # -- info.json + preview -----------------------------------------------------------------------
    step(0.91, "Rendering the preview images")
    previews, spawn_previews = _preview_images(
        level_dir, level_id, opts, catalog, hm, size, root, spawns, eo,
        (road_entities, foliage_entities, ground_entities, water_entities, roadside_entities, building_entities),
        lambda f, label: step(0.91 + 0.04 * f, label))
    deps = {k: sorted(v) for k, v in opts.dependencies.items()}
    from src.core.watermark import CREDIT_LINE, TAG
    desc = opts.description or ("" if opts.credit else "Generated with Terrano.")
    if deps:
        desc += "\n\nRequires mods: " + ", ".join(sorted(deps))
    if opts.credit:
        desc = (desc.lstrip("\n") + "\n\n" if desc.strip() else "") + CREDIT_LINE
    info = {
        "title": opts.title or level_id,
        "description": desc,
        "authors": opts.authors or "Terrano",
        "previews": previews,
        "size": [int(round(size)), int(round(size))],
        "defaultSpawnPointName": spawns[0][0],
        "spawnPoints": [{"translationId": title, "objectname": name, "preview": spawn_previews.get(name, "")}
                        for name, title, _xyz, _rot, _sp in spawns],
        "isAuxiliary": False,
        "supportsTraffic": bool(road_entities),
        "supportsTimeOfDay": True,
        "terrano_dependencies": deps,
        "terrano": dict(TAG),
    }
    with open(os.path.join(level_dir, "info.json"), "w", encoding="utf-8") as f:
        json.dump(info, f, indent=2)

    # -- warnings ------------------------------------------------------------------------------------
    if see_through:
        opts.warnings.append("Bridge deck materials " + ", ".join(see_through) + " are translucent (decal "
                             "materials): the decks will be see-through. Pick opaque mesh materials.")
    for what, names in res.missing.items():
        if names:
            shown = sorted(names)
            opts.warnings.append(f"{what.capitalize()}s not found (they will be missing in game): "
                                 + ", ".join(shown[:12]) + (f" and {len(shown) - 12} more" if len(shown) > 12
                                                            else ""))
    zip_note = ""
    if opts.zip_path:
        step(0.95, "Writing the mod zip")
        n = zip_level(level_dir, level_id, opts.zip_path)
        zip_note = f"\nMod zip: {opts.zip_path} ({n} files)"

    lines = [f"Created level '{info['title']}' in {level_dir}",
             msg.split("\n\nWarnings")[0].replace(" to " + level_dir, ""),
             f"Definitions written: {len(res.terrain)} terrain materials, {len(res.materials)} materials, "
             f"{len(res.forest)} forest items" + (f"; {copied} project files copied" if copied else "") + "."]
    if deps:
        lines.append("Requires mods: " + "; ".join(f"{k} ({', '.join(v[:4])}{'...' if len(v) > 4 else ''})"
                                                   for k, v in sorted(deps.items())))
    out = "\n".join(lines) + zip_note
    if opts.warnings:
        out += "\n\nWarnings:\n- " + "\n- ".join(opts.warnings)
    return True, out, level_dir


def zip_level(level_dir, level_id, zip_path):
    """Write the level as an installable mod zip (levels/<id>/...). Returns the file count."""
    os.makedirs(os.path.dirname(os.path.abspath(zip_path)), exist_ok=True)
    n = 0
    tmp = zip_path + ".tmp"
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for root, _dirs, files in os.walk(level_dir):
            for f in files:
                p = os.path.join(root, f)
                rel = os.path.relpath(p, level_dir).replace("\\", "/")
                if rel.startswith("forest.terrano_backup/") or rel == "main.decals.terrano_backup.json":
                    continue
                zf.write(p, f"levels/{level_id}/{rel}")
                n += 1
    os.replace(tmp, zip_path)
    return n
