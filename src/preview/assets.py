"""
Asset loading for the Real preview (Qt- and GL-free; runs on a worker thread).

Materials resolve like the game: the best-ranked definition of a name (or `mapTo`), Stage 0's
colour map (baseColorMap / colorMap / diffuseMap), its separate opacity map (foliage and grass keep
alpha there), normal map, alphaTest / alphaRef, translucency and colour factor. Shapes load every
detail level, merged per material, highest detail first.
"""
import threading
from dataclasses import dataclass, field

import numpy as np

TEXTURE_PX = 1024
COLOR_KEYS = ("baseColorMap", "colorMap", "diffuseMap")


@dataclass
class MaterialMaps:
    name: str
    color: str = None               # texture vpaths (resolved, existing) or None
    opacity: str = None
    normal: str = None
    factor: tuple = (1.0, 1.0, 1.0, 1.0)
    alpha_test: bool = False
    alpha_ref: float = 0.5          # 0..1
    translucent: bool = False
    double_sided: bool = False
    # PBR data maps (linear) and factors; a factor multiplies its map, or stands alone without one
    roughness: str = None
    metallic: str = None
    ao: str = None
    roughness_factor: float = None
    metallic_factor: float = None

    @property
    def has_pack(self):
        return bool(self.roughness or self.metallic or self.ao)


def _stage(obj):
    st = obj.get("Stages")
    if isinstance(st, list) and st and isinstance(st[0], dict):
        return st[0]
    return obj


def _first(stage, obj, keys):
    for k in keys:
        for src in (stage, obj):
            v = src.get(k)
            if isinstance(v, list) and v:
                v = v[0]
            if isinstance(v, str) and v:
                return v
    return None


def _floats(v, n, default):
    if isinstance(v, str):
        v = v.split()
    try:
        vals = [float(x) for x in (v if isinstance(v, (list, tuple)) else [v])]
    except (TypeError, ValueError):
        return default
    return tuple((vals + list(default[len(vals):]))[:n]) if vals else default


def material_maps(catalog, name, prefer_level=None):
    """MaterialMaps for a material name (or a Collada material bound by mapTo), or a plain one."""
    out = MaterialMaps(name)
    if catalog is None or not name:
        return out
    try:
        cands = sorted(catalog.candidates("material", name), key=lambda a: catalog._rank(a, prefer_level))
    except Exception:
        cands = []
    for a in cands:
        obj = catalog.definition(a) if a.vpath else None
        if not isinstance(obj, dict):
            continue
        mm = maps_from_definition(obj, a.vpath, catalog.vfs, name)
        if mm.color is None and a is not cands[-1]:
            continue                                    # a broken duplicate: try the next one
        return mm
    return out


def maps_from_definition(obj, vpath, vfs, name=None):
    """MaterialMaps of one Material definition dict (texture paths relative to `vpath`, resolved in `vfs`)."""
    from src.assets.catalog import _resolve_rel
    out = MaterialMaps(name or obj.get("name", ""))
    st = _stage(obj)

    def path(keys):
        p = _first(st, obj, keys)
        if not p:
            return None
        for cand in ((_resolve_rel(p, vpath), p.lstrip("/")) if vpath else (p.lstrip("/"),)):
            try:
                if vfs.exists(cand):
                    return cand
            except Exception:
                pass
        return None
    out.color = path(COLOR_KEYS)
    out.opacity = path(("opacityMap",))
    out.normal = path(("normalMap",))
    out.roughness = path(("roughnessMap",))
    out.metallic = path(("metallicMap",))
    out.ao = path(("ambientOcclusionMap", "aoMap"))
    for attr, key in (("roughness_factor", "roughnessFactor"), ("metallic_factor", "metallicFactor")):
        v = st.get(key, obj.get(key))
        try:
            setattr(out, attr, float(v[0] if isinstance(v, (list, tuple)) else v) if v is not None else None)
        except (TypeError, ValueError):
            pass
    out.factor = _floats(st.get("baseColorFactor", st.get("diffuseColor", obj.get("diffuseColor"))), 4,
                         (1.0, 1.0, 1.0, 1.0))
    at = obj.get("alphaTest", st.get("alphaTest"))
    out.alpha_test = str(at).lower() in ("1", "true")
    ref = obj.get("alphaRef", st.get("alphaRef"))
    try:
        out.alpha_ref = float(ref) / 255.0 if ref is not None else 0.5
    except (TypeError, ValueError):
        pass
    out.translucent = str(obj.get("translucent", "")).lower() in ("1", "true")
    out.double_sided = str(obj.get("doubleSided", "")).lower() in ("1", "true")
    return out


class TextureCache:
    """RGBA uint8 arrays by (color, opacity) path pair, thread-safe."""

    def __init__(self, vfs, max_px=TEXTURE_PX):
        self.vfs = vfs
        self.max_px = max_px
        self._cache = {}
        self._lock = threading.Lock()

    def rgba(self, color, opacity=None, max_px=None):
        from src.assets.textures import load_texture
        from PIL import Image
        max_px = max_px or self.max_px
        key = (color, opacity, max_px)
        with self._lock:
            if key in self._cache:
                return self._cache[key]
        arr = None
        img = load_texture(self.vfs, color, max_px) if color else None
        if img is not None:
            arr = np.array(img.convert("RGBA"))
            if opacity:
                op = load_texture(self.vfs, opacity, max_px)
                if op is not None:
                    o = np.asarray(op.convert("L").resize((arr.shape[1], arr.shape[0]), Image.Resampling.BILINEAR))
                    arr[..., 3] = o
        with self._lock:
            self._cache[key] = arr
        return arr


    def normal(self, path, max_px=512):
        """RGBA uint8 normal map (linear data; rgb = xyz * 0.5 + 0.5, z rebuilt from x/y for
        two-channel maps), or None."""
        return self._data(("nrm", path, max_px), lambda: self._load_normal(path, max_px))

    def _load_normal(self, path, max_px):
        from src.assets.textures import load_texture
        img = load_texture(self.vfs, path, max_px) if path else None
        if img is None:
            return None
        a = np.asarray(img.convert("RGBA"), np.float32) / 255.0
        xy = a[..., :2] * 2.0 - 1.0
        z = np.sqrt(np.clip(1.0 - (xy ** 2).sum(-1), 0.0, 1.0))
        return np.dstack([a[..., 0], a[..., 1], z * 0.5 + 0.5, np.ones_like(z)]).__mul__(255).astype(np.uint8)

    def pack(self, mm, max_px=512):
        """RGBA uint8 (r roughness, g metallic, b ambient occlusion) of a material's data maps (missing
        ones from its factors), or None when it has none."""
        if not mm.has_pack:
            return None
        return self._data(("pack", mm.roughness, mm.metallic, mm.ao, mm.roughness_factor, mm.metallic_factor,
                           max_px), lambda: self._load_pack(mm, max_px))

    def _load_pack(self, mm, max_px):
        from src.assets.textures import load_texture
        from PIL import Image
        imgs = [load_texture(self.vfs, p, max_px) if p else None for p in (mm.roughness, mm.metallic, mm.ao)]
        sizes = [im.size for im in imgs if im is not None]
        if not sizes:
            return None
        size = max(sizes)
        defaults = (1.0 if mm.roughness_factor is None else mm.roughness_factor,
                    0.0 if mm.metallic_factor is None else mm.metallic_factor, 1.0)
        chans = []
        for k, im in enumerate(imgs):
            if im is None:
                chans.append(np.full((size[1], size[0]), defaults[k] * 255.0, np.float32))
                continue
            c = np.asarray(im.convert("L").resize(size, Image.Resampling.BILINEAR), np.float32)
            if k < 2 and (mm.roughness_factor, mm.metallic_factor)[k] is not None:
                c = c * (mm.roughness_factor, mm.metallic_factor)[k]
            chans.append(c)
        out = np.dstack(chans + [np.full((size[1], size[0]), 255.0, np.float32)])
        return np.clip(out, 0, 255).astype(np.uint8)

    def _data(self, key, fn):
        with self._lock:
            if key in self._cache:
                return self._cache[key]
        arr = fn()
        with self._lock:
            self._cache[key] = arr
        return arr


@dataclass
class MeshGroup:
    """One material's triangles in one LOD."""
    material: str
    positions: np.ndarray       # (n, 3) float32, model space (z up)
    normals: np.ndarray
    uvs: np.ndarray             # (n, 2), v flipped for GL (Collada v=0 is the image bottom)
    color: tuple                # Collada effect colour (no texture)
    image: str = None           # the dae's own texture path (fallback)


@dataclass
class ShapeData:
    ref: str                                    # shape vpath or forest item name
    level: str = None
    lods: list = field(default_factory=list)    # [(detail size or None, [MeshGroup])], highest first
    billboard: int = None                       # autobillboard pixel size
    radius: float = 1.0
    centre_z: float = 0.0
    bounds: tuple = None                        # (min, max) of the highest LOD
    error: str = None
    materials: dict = None                      # {material: MaterialMaps} of shapes made in memory

    @property
    def sizes(self):
        return [d for d, _ in self.lods]


def _merge(model):
    groups = {}
    for part in model.parts:
        g = groups.setdefault(part.material, {"p": [], "n": [], "uv": [], "color": part.color, "image": part.image})
        g["p"].append(part.positions)
        g["n"].append(part.normals)
        uv = part.uvs if part.uvs is not None else np.zeros((len(part.positions), 2), np.float32)
        uv = uv.copy()
        uv[:, 1] = 1.0 - uv[:, 1]
        g["uv"].append(uv)
    return [MeshGroup(m, np.concatenate(g["p"]).astype(np.float32), np.concatenate(g["n"]).astype(np.float32),
                      np.concatenate(g["uv"]).astype(np.float32), g["color"], g["image"])
            for m, g in groups.items()]


def shape_for(catalog, ref):
    """Catalog shape asset for a TSStatic shape path or a forest item name, or None."""
    if catalog is None or not ref:
        return None
    if "/" in ref or ref.lower().endswith((".dae", ".cdae")):
        return catalog.shape(ref)
    fi = catalog.find("forest_item", ref)
    return catalog.shape(fi.meta.get("shape", "")) if fi is not None else None


def load_shape(catalog, ref):
    """ShapeData for a shape path or forest item name (every LOD), with `error` set on failure."""
    from src.assets.collada import parse_collada_lods
    out = ShapeData(ref)
    shape = shape_for(catalog, ref)
    if shape is None:
        out.error = "not in the asset library"
        return out
    out.level = shape.level
    if not shape.meta.get("dae", shape.vpath.lower().endswith(".dae")):
        out.error = "compiled .cdae only"
        return out
    vpath = shape.vpath if shape.vpath.lower().endswith(".dae") else shape.vpath.rsplit(".", 1)[0] + ".dae"
    try:
        lods, out.billboard = parse_collada_lods(catalog.vfs.read(vpath))
    except Exception as e:
        out.error = f"unreadable ({e})"
        return out
    out.lods = [(d, _merge(m)) for d, m in lods if m.parts]
    if not out.lods:
        out.error = "no geometry"
        return out
    allp = np.concatenate([g.positions for g in out.lods[0][1]])
    mn, mx = allp.min(0), allp.max(0)
    out.bounds = (mn, mx)
    centre = (mn + mx) / 2.0
    out.centre_z = float(centre[2])
    out.radius = float(max(np.linalg.norm(allp - centre, axis=1).max(), 0.05))
    out.image_dir = vpath.rsplit("/", 1)[0] if "/" in vpath else ""
    return out


def part_texture(catalog, shape_data, group):
    """MaterialMaps for a mesh group; falls back to the dae's own image when no Material exists. Shapes made
    in memory (`ShapeData.materials`, the Tree Editor's Real view) carry their own."""
    own = getattr(shape_data, "materials", None)
    if own and group.material in own:
        return own[group.material]
    mm = material_maps(catalog, group.material, shape_data.level)
    if mm.color is None and group.image:
        img = group.image.replace("\\", "/")
        base = getattr(shape_data, "image_dir", "")
        cand = img.lstrip("/") if img.startswith("/") else f"{base}/{img}".lstrip("/")
        try:
            if catalog.vfs.exists(cand):
                mm.color = cand
        except Exception:
            pass
    return mm
