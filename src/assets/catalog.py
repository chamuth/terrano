"""
Asset catalog: shapes, materials, terrain materials and forest items found in an AssetVFS.

Scanning reads each container's file list plus its `*.materials.json`, `materials.cs`,
`managedItemData.json/.cs` and `managedDecalData.json` files. Results are cached per container (gzip JSON, keyed by the zip's
mtime and size), so after the first scan only changed zips are re-read.

Names are global within a BeamNG level but repeat across levels; `find()` prefers the project,
then the target level, then the game's common content, then other game levels, user levels and mods.
"""
import gzip
import json
import os
import re
from dataclasses import dataclass, field

import numpy as np

from src.assets.vfs import AssetVFS, norm, level_of, display_path, discover_sources

CACHE_VERSION = 9
# Official levels preferred when several define the same name (template first: small, self-contained)
PREFERRED_LEVELS = ("template", "italy", "west_coast_usa", "east_coast_usa", "utah", "johnson_valley",
                    "small_island", "industrial", "jungle_rock_island", "hirochi_raceway", "derby", "cliff")
# Engine built-ins: not defined in any game data file, but always available (MeshRoad defaults)
BUILTIN_MATERIALS = ("DefaultRoadMaterialTop", "DefaultRoadMaterialOther", "WarningMaterial")
KINDS = ("shape", "material", "terrain_material", "forest_item", "groundcover", "texture_set", "decal",
         "prefab", "lot", "sound")
SOUND_EXTS = (".ogg", ".wav", ".flac")
KIND_LABELS = {
    "shape": "Models", "material": "Materials", "terrain_material": "Terrain Materials",
    "forest_item": "Forest Items", "groundcover": "Grass (GroundCover)", "texture_set": "Texture Sets",
    "decal": "Decals (DecalData)", "prefab": "Prefabs", "lot": "Lot Templates",
    "sound": "Sounds",
}
# Field specs used by entity properties: a kind, a "|"-separated list of kinds, or decal_material
FIELD_KINDS = {
    "decal_material": ("material",),
}
TEXTURE_KEYS_MATERIAL = ("baseColorMap", "colorMap", "diffuseMap")
TEXTURE_KEYS_TERRAIN = ("baseColorDetailTex", "diffuseMap", "detailMap", "baseColorBaseTex")


def spec_kinds(spec):
    """Asset kinds accepted by a field spec ('forest_item', 'shape|forest_item', 'decal_material')."""
    kinds = []
    for part in str(spec or "").split("|"):
        kinds += FIELD_KINDS.get(part, (part,))
    return tuple(k for k in kinds if k in KINDS)


def loads_lenient(text):
    """BeamNG JSON allows comments and trailing commas."""
    try:
        return json.loads(text)
    except ValueError:
        pass
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    text = re.sub(r"(?m)^\s*//.*$", "", text)
    text = re.sub(r",\s*([}\]])", r"\1", text)
    return json.loads(text)


@dataclass(eq=False)
class Asset:
    kind: str
    name: str
    vpath: str                  # defining file (materials.json for materials, the .dae for shapes)
    source: object = None       # vfs.Source
    level: str = None
    meta: dict = field(default_factory=dict)

    @property
    def source_id(self):
        return self.source.id if self.source else ""

    @property
    def source_label(self):
        if self.source is None:
            return ""
        if self.source.kind == "project":
            return "Project"
        return {"game": "Game", "mod": "Mod", "user_level": "User level", "project": "Project"}.get(
            self.source.kind, self.source.kind) + ": " + self.source.label

    @property
    def is_mod(self):
        return self.source is not None and self.source.kind == "mod"

    @property
    def ref(self):
        """The string a property stores for this asset: a shape's path; a GroundCover's level/name
        (they are scene objects, so names repeat across levels); otherwise its name."""
        if self.kind in ("shape", "prefab", "sound"):
            return display_path(self.meta.get("path", self.vpath))
        if self.kind == "groundcover" and self.level:
            return f"{self.level}/{self.name}"
        return self.name

    def preview_texture(self):
        return self.meta.get("preview")

    def to_dict(self):
        return {"kind": self.kind, "name": self.name, "vpath": self.vpath, "level": self.level, "meta": self.meta}


# -- parsing ---------------------------------------------------------------------------------------
def _first_texture(obj, keys):
    stages = obj.get("Stages")
    if isinstance(stages, list):
        for st in stages:
            if isinstance(st, dict):
                for k in keys:
                    if isinstance(st.get(k), str) and st[k]:
                        return st[k]
    for k in keys:
        v = obj.get(k)
        if isinstance(v, str) and v:
            return v
        if isinstance(v, list) and v and isinstance(v[0], str) and v[0]:
            return v[0]
    return None


def _textures(obj):
    """All texture path strings referenced by a material object (Stages included)."""
    out = []

    def visit(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if isinstance(v, str) and (k.endswith(("Map", "Tex")) or k in ("texture",)) and v:
                    out.append(v)
                else:
                    visit(v)
        elif isinstance(o, list):
            for v in o:
                visit(v)
    visit(obj)
    return out


def _resolve_rel(path, file_vpath):
    """Material texture paths may be absolute (/levels/..) or relative to the materials file."""
    if not path:
        return path
    p = path.replace("\\", "/")
    if p.startswith("/") or p.lower().startswith(("levels/", "art/", "assets/", "core/", "terrano_project/")):
        return p.lstrip("/")
    base = os.path.dirname(file_vpath.replace("\\", "/"))
    return os.path.normpath(os.path.join(base, p)).replace("\\", "/")


def _is_decal_material(obj, vpath):
    lp = vpath.lower()
    name = str(obj.get("name", "")).lower()
    return any(t in lp for t in ("/road", "decal")) or name.startswith(("m_line", "road_", "m_road")) or \
        bool(obj.get("translucent")) and ("line" in name or "road" in name)


def parse_materials(data, vpath):
    """Records from a *.materials.json object."""
    out = []
    if not isinstance(data, dict):
        return out
    for key, obj in data.items():
        if not isinstance(obj, dict):
            continue
        cls = obj.get("class")
        if cls == "Material":
            name = obj.get("name") or key
            tex = _first_texture(obj, TEXTURE_KEYS_MATERIAL)
            meta = {"mapTo": obj.get("mapTo") or "", "preview": _resolve_rel(tex, vpath) if tex else None,
                    "decal": _is_decal_material(obj, vpath), "key": key}
            out.append(("material", name, meta))
        elif cls == "TerrainMaterial":
            name = obj.get("internalName") or obj.get("name") or key
            tex = _first_texture(obj, TEXTURE_KEYS_TERRAIN)
            base = obj.get("baseColorBaseTex")
            meta = {"key": key, "preview": _resolve_rel(tex, vpath) if tex else None,
                    "base": _resolve_rel(base, vpath) if isinstance(base, str) and base else None,
                    "groundmodel": obj.get("groundmodelName", "")}
            out.append(("terrain_material", name, meta))
        elif cls == "TerrainMaterialTextureSet":
            out.append(("texture_set", obj.get("name") or key, {"key": key}))
        elif cls in ("TSForestItemData", "ForestItemData"):
            name = obj.get("internalName") or obj.get("name") or key
            shape = obj.get("shapeFile") or obj.get("shapeName") or ""
            out.append(("forest_item", name, {"shape": norm(shape), "key": key}))
        elif cls == "DecalData":
            # Decal instance types (main.decals.json rows reference them by name), from a level's
            # art/decals/managedDecalData.json: a material plus texture rectangles of its atlas
            name = obj.get("name") or key
            out.append(("decal", name, {"key": key, "material": str(obj.get("material") or ""),
                                        "rects": decal_rect_count(obj)}))
    return out


def decal_rect_count(obj):
    """Usable texture rectangles of a DecalData (instances pick one by index): textureCoordCount is
    the last valid index; without textureCoords the whole texture is the only one."""
    coords = obj.get("textureCoords")
    if not isinstance(coords, list) or not coords:
        return 1
    try:
        n = int(obj.get("textureCoordCount", len(coords) - 1)) + 1
    except (TypeError, ValueError):
        n = len(coords)
    return int(np.clip(n, 1, len(coords))) if n > 0 else 1


def _groundcover_objects(text):
    """GroundCover objects of a mission file (NDJSON items.level.json), in file order."""
    out = []
    for line in text.splitlines():
        if '"GroundCover"' not in line:
            continue
        try:
            o = json.loads(line)
        except ValueError:
            continue
        if isinstance(o, dict) and o.get("class") == "GroundCover":
            out.append(o)
    return out


def parse_groundcovers(text, vpath):
    """Records for GroundCover objects (grass / small plant presets placed on terrain layers)."""
    recs = []
    for k, o in enumerate(_groundcover_objects(text)):
        types = [t for t in (o.get("Types") or []) if isinstance(t, dict)
                 and (t.get("billboardUVs") or t.get("shapeFilename"))]
        if not types:
            continue
        name = str(o.get("name") or f"groundcover_{k}")
        recs.append({"kind": "groundcover", "name": name, "vpath": vpath, "meta": {
            "material": o.get("material") or "", "index": k, "types": len(types),
            "layers": sorted({str(t["layer"]) for t in types if t.get("layer")}),
            "shapes": sorted({norm(t["shapeFilename"]) for t in types if t.get("shapeFilename")}),
            "size": max([float(t.get("sizeMax") or t.get("sizeMin") or 1.0) for t in types] or [1.0])}})
    return recs


_CS_OBJ = re.compile(r"(?:singleton|new)\s+(Material|TerrainMaterial|TSForestItemData)\s*\(\s*([^)\s:]+)[^)]*\)\s*\{(.*?)\};",
                     re.S | re.I)
_CS_FIELD = re.compile(r"(\w+)\s*(?:\[\s*(\d+)\s*\])?\s*=\s*\"([^\"]*)\"\s*;")


def _cs_objects(text):
    data = {}
    for cls, name, body in _CS_OBJ.findall(text):
        obj = {"class": {"material": "Material", "terrainmaterial": "TerrainMaterial",
                         "tsforestitemdata": "TSForestItemData"}[cls.lower()], "name": name}
        for k, idx, v in _CS_FIELD.findall(body):
            if idx not in ("", "0"):
                continue
            obj[k] = v
        data[name] = obj
    return data


def parse_materials_cs(text, vpath):
    """Older TorqueScript definitions (materials.cs / managedItemData.cs)."""
    return parse_materials(_cs_objects(text), vpath)


def parse_prefab_record(data, vpath):
    """Record for a prefab file: object count and the shapes it uses (nested prefabs listed apart)."""
    from src.assets.prefab import parse_prefab, prefab_stem
    objs = parse_prefab(data.decode("utf-8-sig", errors="replace"))
    if not objs:
        return None
    shapes = sorted({norm(o["shapeName"]) for o in objs if o.get("shapeName")})
    nested = sorted({norm(o["filename"]) for o in objs if o["class"] == "Prefab" and o.get("filename")})
    return {"kind": "prefab", "name": prefab_stem(os.path.basename(vpath)), "vpath": vpath,
            "meta": {"objects": len(objs), "shapes": shapes[:64], "prefabs": nested[:16]}}


def parse_lot_record(data, vpath):
    """Record for a Terrano lot template (`*.lot.json`)."""
    try:
        obj = loads_lenient(data.decode("utf-8-sig", errors="replace"))
    except Exception:
        return None
    if not isinstance(obj, dict) or not isinstance(obj.get("objects"), list):
        return None
    name = str(obj.get("name") or os.path.basename(vpath)[:-len(".lot.json")])
    return {"kind": "lot", "name": name, "vpath": vpath,
            "meta": {"roles": [str(r) for r in obj.get("roles", [])][:8], "objects": len(obj["objects"])}}


def scan_container(vfs, container):
    """Scan one container: indexable files and asset records (as plain dicts, cache-friendly)."""
    files = container.list_files()
    records = []
    shapes = {}
    for vpath, member in files:
        low = vpath.lower()
        base = os.path.basename(low)
        if low.endswith((".prefab", ".prefab.json", ".lot.json")):
            try:
                data = vfs.read_member(container, member)
                rec = parse_lot_record(data, vpath) if low.endswith(".lot.json") else \
                    parse_prefab_record(data, vpath)
            except Exception:
                rec = None
            if rec is not None:
                records.append(rec)
            continue
        if low.endswith(SOUND_EXTS):
            records.append({"kind": "sound", "name": os.path.basename(vpath).rsplit(".", 1)[0], "vpath": vpath,
                            "meta": {}})
            continue
        if low.endswith((".dae", ".cdae")):
            stem = low.rsplit(".", 1)[0]
            rec = shapes.setdefault(stem, {"kind": "shape", "name": os.path.basename(vpath).rsplit(".", 1)[0],
                                           "vpath": vpath, "meta": {"dae": False, "cdae": False}})
            if low.endswith(".dae"):
                rec["meta"]["dae"] = True
                rec["vpath"] = vpath            # prefer the .dae as the reference path
            else:
                rec["meta"]["cdae"] = True
            continue
        if base == "items.level.json":
            try:
                data = vfs.read_member(container, member)
            except Exception:
                continue
            if b'"GroundCover"' in data:
                records += parse_groundcovers(data.decode("utf-8-sig", errors="replace"), vpath)
            continue
        is_json = base.endswith("materials.json") or base in ("manageditemdata.json", "manageddecaldata.json")
        is_cs = base.endswith(("materials.cs", "manageditemdata.cs"))
        if not (is_json or is_cs):
            continue
        try:
            text = vfs.read_member(container, member).decode("utf-8-sig", errors="replace")
            parsed = parse_materials(loads_lenient(text), vpath) if is_json else parse_materials_cs(text, vpath)
        except Exception:
            continue
        for kind, name, meta in parsed:
            records.append({"kind": kind, "name": str(name), "vpath": vpath, "meta": meta})
    records.extend(shapes.values())
    return files, records


class AssetCatalog:
    def __init__(self, vfs=None):
        self.vfs = vfs if vfs is not None else AssetVFS()
        self.assets = []
        self._by_name = {}      # (kind, lower name) -> [Asset]
        self._by_mapto = {}     # lower mapTo -> [Asset] (materials)
        self._by_path = {}      # norm vpath -> Asset (shapes)
        self.scan_stats = {}
        self._def_cache = {}
        self._builtins = {}

    # -- construction ----------------------------------------------------------------------------
    @classmethod
    def from_folders(cls, install=None, user=None, project_dir=None):
        return cls(AssetVFS(discover_sources(install, user, project_dir)))

    def scan(self, cache_path=None, progress=None, cancel=None):
        """Index every container of the VFS. progress(done, total, label); cancel() -> bool."""
        cache = _load_cache(cache_path)
        new_cache = {}
        self.vfs.clear_index()
        self.assets = []
        containers = self.vfs.containers
        hits = 0
        for i, c in enumerate(containers):
            if cancel and cancel():
                break
            if progress:
                progress(i, len(containers), os.path.basename(c.path))
            sig = c.signature()
            cached = cache.get(c.path)
            if sig is not None and cached and cached.get("sig") == sig:
                files = [(f, f) for f in cached["files"]]       # zip members are vpaths
                records = cached["records"]
                hits += 1
            else:
                files, records = scan_container(self.vfs, c)
            if sig is not None:
                new_cache[c.path] = {"sig": sig, "files": [f for f, _m in files], "records": records}
            self.vfs.mount(c, files)
            for r in records:
                self.assets.append(Asset(r["kind"], r["name"], r["vpath"], c.source,
                                         level_of(r["vpath"]), r.get("meta") or {}))
        if progress:
            progress(len(containers), len(containers), "")
        self.assets += builtin_lot_assets()
        self._reindex()
        if cache_path and not (cancel and cancel()):
            _save_cache(cache_path, new_cache)
        self.scan_stats = {"containers": len(containers), "cached": hits, "files": len(self.vfs),
                           "assets": len(self.assets)}
        return self

    def _reindex(self):
        self._by_name.clear()
        self._by_mapto.clear()
        self._by_path.clear()
        for a in self.assets:
            self._by_name.setdefault((a.kind, a.name.lower()), []).append(a)
            if a.kind == "material" and a.meta.get("mapTo"):
                self._by_mapto.setdefault(str(a.meta["mapTo"]).lower(), []).append(a)
            if a.kind in ("prefab", "sound"):
                key = norm(a.vpath)
                cur = self._by_path.get(key)
                if cur is None or cur.source.priority > a.source.priority:
                    self._by_path[key] = a
            if a.kind == "shape":
                key = norm(a.vpath)
                cur = self._by_path.get(key)
                if cur is None or cur.source.priority > a.source.priority:
                    self._by_path[key] = a
                stem = key.rsplit(".", 1)[0]
                for ext in (".dae", ".cdae"):
                    self._by_path.setdefault(stem + ext, a)

    # -- queries ---------------------------------------------------------------------------------
    def _rank(self, a, prefer_level):
        src = a.source
        if src is None:
            return 9
        if src.kind == "project":
            return 0
        if prefer_level and a.level == prefer_level.lower():
            return 1
        if src.kind == "game" and a.level is None:
            return 2
        if src.kind == "game":
            lv = a.level or ""
            return 3 + (PREFERRED_LEVELS.index(lv) if lv in PREFERRED_LEVELS else len(PREFERRED_LEVELS)) / 100
        if src.kind == "user_level":
            return 4
        return 5

    def builtin(self, kind, name):
        """Synthetic asset for engine built-in materials."""
        if kind != "material":
            return None
        match = next((b for b in BUILTIN_MATERIALS if b.lower() == str(name).strip().lower()), None)
        if match is None:
            return None
        if match not in self._builtins:
            from src.assets.vfs import Source
            src = Source("game:builtin", "Engine built-in", "game")
            self._builtins[match] = Asset("material", match, "", src, None, {"builtin": True})
        return self._builtins[match]

    def rank(self, asset, prefer_level=None):
        return self._rank(asset, prefer_level)

    def candidates(self, kind, name):
        name = str(name).strip()
        if kind == "groundcover" and "/" in name:       # level-qualified: "<level>/<name>"
            level, _, bare = name.partition("/")
            return [a for a in self._by_name.get((kind, bare.lower()), []) if (a.level or "") == level.lower()]
        out = list(self._by_name.get((kind, name.lower()), []))
        if kind == "material":
            out += [a for a in self._by_mapto.get(str(name).strip().lower(), []) if a not in out]
        return out

    def find(self, kind, name, prefer_level=None):
        """Best asset of a kind for a name (or a shape / prefab path)."""
        if kind == "shape":
            return self.shape(name)
        if kind == "prefab" and ("/" in str(name) or str(name).lower().endswith((".prefab", ".json"))):
            return self.prefab(name)
        cands = self.candidates(kind, name)
        if not cands:
            return self.builtin(kind, name)
        return min(cands, key=lambda a: self._rank(a, prefer_level))

    def shape(self, path):
        a = self._by_path.get(norm(path))
        return a if a is not None and a.kind == "shape" else None

    def prefab(self, path):
        a = self._by_path.get(norm(path))
        return a if a is not None and a.kind == "prefab" else None

    def sound(self, path):
        a = self._by_path.get(norm(path))
        return a if a is not None and a.kind == "sound" else None

    def resolve(self, spec, value, prefer_level=None):
        """Asset for a field value given its spec ('forest_item', 'shape|forest_item', ...)."""
        value = str(value).strip()
        if not value:
            return None
        kinds = spec_kinds(spec)
        if kinds == ("groundcover",):
            return self.find("groundcover", value, prefer_level)
        if value.lower().endswith((".prefab", ".prefab.json")):
            return self.prefab(value) if "prefab" in kinds else None
        if value.lower().endswith(SOUND_EXTS):
            return self.sound(value) if "sound" in kinds else None
        if "/" in value or value.lower().endswith((".dae", ".cdae")):
            return self.shape(value) if "shape" in kinds else None
        for k in kinds:
            if k == "shape":
                continue
            a = self.find(k, value, prefer_level)
            if a is not None:
                return a
        return None

    def query(self, kinds=None, source_id=None, text="", decal_only=False, limit=None, source_kind=None,
              only=None):
        """Assets filtered by kinds, source (id or kind), search words, decal flag, or an `only` set."""
        kinds = tuple(kinds) if kinds else None
        words = [w for w in str(text).lower().split() if w]
        out = []
        for a in (self.assets if only is None else [x for x in self.assets if x in only]):
            if kinds and a.kind not in kinds:
                continue
            if source_id and a.source_id != source_id:
                continue
            if source_kind and (a.source is None or a.source.kind != source_kind):
                continue
            if decal_only and a.kind == "material" and not a.meta.get("decal"):
                continue
            if words:
                hay = (a.name + " " + a.vpath).lower()
                if not all(w in hay for w in words):
                    continue
            out.append(a)
            if limit and len(out) >= limit:
                break
        return out

    def preview_texture(self, asset):
        """Texture to show for an asset (a GroundCover shows its billboard material's atlas)."""
        if asset.kind in ("groundcover", "decal"):
            return self.material_texture(asset.meta.get("material", ""), asset.level)
        return asset.preview_texture()

    def definition(self, asset):
        """The asset's full JSON object, re-read from its defining file (not kept in the scan cache)."""
        if asset.kind == "shape":
            return None
        if asset.kind == "groundcover":
            try:
                text = self._read_from_source(asset).decode("utf-8-sig", errors="replace")
                objs = _groundcover_objects(text)
                return objs[asset.meta.get("index", 0)]
            except Exception:
                return None
        key = (asset.source_id, asset.vpath)
        data = self._def_cache.get(key)
        if data is None:
            try:
                text = self._read_from_source(asset).decode("utf-8-sig", errors="replace")
                if asset.vpath.lower().endswith(".cs"):
                    data = {name: obj for name, obj in _cs_objects(text).items()}
                else:
                    data = loads_lenient(text)
            except Exception:
                data = {}
            if len(self._def_cache) > 64:
                self._def_cache.clear()
            self._def_cache[key] = data
        obj = data.get(asset.meta.get("key", asset.name))
        if obj is None:   # keyed by something else: match on name / internalName
            for o in data.values():
                if isinstance(o, dict) and asset.name in (o.get("internalName"), o.get("name")):
                    return o
        return obj

    def _read_from_source(self, asset):
        """Read the asset's file from its own source (a lower-priority duplicate may be shadowed)."""
        for c in asset.source.containers if asset.source else ():
            member = asset.vpath if c.is_zip else asset.vpath[len(c.prefix):]
            try:
                return self.vfs.read_member(c, member)
            except (KeyError, OSError):
                continue
        return self.vfs.read(asset.vpath)

    def material_texture(self, name, prefer_level=None):
        """Existing preview texture for a material name: the best-ranked definition whose texture exists."""
        cands = sorted(self.candidates("material", name), key=lambda a: self._rank(a, prefer_level))
        for a in cands:
            tex = a.preview_texture()
            if tex and self.vfs.exists(tex):
                return tex
        return None

    def material_for(self, name, prefer_level=None):
        """Material by name or mapTo (shape materials are bound through mapTo)."""
        return self.find("material", name, prefer_level)

    def textures(self, source_id=None):
        from src.assets.vfs import TEXTURE_EXTS
        return [v for v, _c in self.vfs.files(source_id, TEXTURE_EXTS)]


def builtin_lot_assets():
    """Lot templates shipped with Terrano (src/settlements/templates), as catalog assets."""
    from src.assets.vfs import Source
    from src.settlements.lots import builtin_templates
    src = Source("terrano:builtin", "Terrano", "game")
    return [Asset("lot", t.name, "terrano/lots/" + t.name + ".lot.json", src, None,
                  {"roles": list(t.roles), "objects": len(t.objects), "builtin": True})
            for t in builtin_templates().values()]


def _load_cache(path):
    if not path or not os.path.exists(path):
        return {}
    try:
        with gzip.open(path, "rt", encoding="utf-8") as f:
            data = json.load(f)
        if data.get("version") != CACHE_VERSION:
            return {}
        return data.get("containers", {})
    except Exception:
        return {}


def _save_cache(path, containers):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=3) as f:
            json.dump({"version": CACHE_VERSION, "containers": containers}, f, separators=(",", ":"))
        os.replace(tmp, path)
    except OSError:
        pass
