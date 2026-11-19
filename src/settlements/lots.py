"""
Lot templates: what goes on one building lot.

A lot is a small composition in its own frame: x to the right, y towards the street (the lot's front),
z up, origin at the centre of its pad. A template (`*.lot.json`, built in under
src/settlements/templates or in the project's assets) lists objects:

    {"name": "us_house_small_a", "roles": ["house"],
     "objects": [{"shape": "/levels/.../house.dae", "pos": [0, 0, 0], "front": "-y"},
                 {"prefab": "/levels/.../porch.prefab.json", "pos": [3, 6, 0], "yaw": 90},
                 {"forest_item": "tree_oak", "pos": [-6, -5, 0]}],
     "footprint": [xmin, ymin, xmax, ymax],          # optional, else from the objects' bounds
     "pad": {"margin": 3, "terrain_material": "concrete"},
     "driveways": [{"x": 4.5, "width": 3.5}]}

An object's `front` names the side of the model that faces the street ("+x", "-x", "+y", "-y"; `yaw`
in degrees, counter-clockwise, can be given instead). A field value can also name a BeamNG prefab or a
single shape directly: `resolve_lot` wraps it in a one-object template centred on its bounds.
"""
import functools
import glob
import json
import os
from dataclasses import dataclass, field

import numpy as np

from src.assets.prefab import parse_prefab, flatten, is_prefab_path, prefab_stem

TEMPLATE_DIR = os.path.join(os.path.dirname(__file__), "templates")
FRONT_YAW = {"+y": 0.0, "-y": 180.0, "+x": 90.0, "-x": -90.0}
DEFAULT_SIZE = 8.0          # m, an object whose bounds are unknown (no asset library)


@dataclass
class LotObject:
    kind: str                # "shape" | "prefab" | "forest_item"
    ref: str
    pos: np.ndarray          # (3,) lot frame
    yaw: float = 0.0         # radians
    scale: float = 1.0


@dataclass
class LotTemplate:
    name: str
    objects: list
    roles: tuple = ()
    footprint: tuple = None          # (xmin, ymin, xmax, ymax) lot frame, None = from bounds
    pad_margin: float = 2.0
    terrain_material: str = ""
    driveways: list = field(default_factory=list)   # [{"x": .., "width": .., "material": ..}]
    source: str = ""                 # file it came from ("" for wrapped shapes/prefabs)


def _object(d):
    for kind in ("shape", "prefab", "forest_item"):
        if d.get(kind):
            ref = str(d[kind])
            break
    else:
        return None
    if "yaw" in d:
        yaw = float(d["yaw"])
    else:
        yaw = FRONT_YAW.get(str(d.get("front", "+y")), 0.0)
    pos = np.zeros(3)
    p = d.get("pos") or [0, 0, 0]
    pos[:len(p[:3])] = [float(v) for v in p[:3]]
    return LotObject(kind, ref, pos, np.radians(yaw), float(d.get("scale", 1.0)))


def template_from_dict(d, source=""):
    objs = [o for o in (_object(x) for x in d.get("objects", []) if isinstance(x, dict)) if o is not None]
    fp = d.get("footprint")
    if fp is not None:
        fp = [float(v) for v in fp]
        if len(fp) == 2:
            fp = (-fp[0] / 2, -fp[1] / 2, fp[0] / 2, fp[1] / 2)
        fp = tuple(fp[:4]) if len(fp) >= 4 else None
    pad = d.get("pad") or {}
    return LotTemplate(name=str(d.get("name") or os.path.basename(source).split(".")[0]), objects=objs,
                       roles=tuple(str(r) for r in d.get("roles", [])), footprint=fp,
                       pad_margin=float(pad.get("margin", 2.0)),
                       terrain_material=str(pad.get("terrain_material", "") or ""),
                       driveways=[dict(x) for x in d.get("driveways", []) if isinstance(x, dict)],
                       source=source)


@functools.lru_cache(maxsize=1)
def builtin_templates():
    """{name: LotTemplate} shipped with Terrano."""
    out = {}
    for path in sorted(glob.glob(os.path.join(TEMPLATE_DIR, "*.lot.json"))):
        try:
            with open(path, encoding="utf-8") as f:
                t = template_from_dict(json.load(f), path)
        except (OSError, ValueError):
            continue
        out[t.name] = t
    return out


def _read(catalog, path):
    return catalog.vfs.read(str(path).lstrip("/")).decode("utf-8-sig", errors="replace")


_PREFAB_CACHE = {}


def prefab_objects(catalog, path):
    """Objects of a prefab (nested prefabs expanded) from the asset library, or ()."""
    if catalog is None:
        return ()
    key = (id(catalog), str(path).lower())
    if key not in _PREFAB_CACHE:
        try:
            objs = tuple(flatten(parse_prefab(_read(catalog, path)), lambda p: _read(catalog, p)))
        except Exception:
            objs = ()
        if len(_PREFAB_CACHE) > 512:
            _PREFAB_CACHE.clear()
        _PREFAB_CACHE[key] = objs
    return _PREFAB_CACHE[key]


def _shape_box(catalog, path):
    """(lo, hi) xyz of a shape's model-space bounds, or None."""
    from src.exporters.beamng import shape_bounds
    b = shape_bounds(catalog, path)
    return None if b is None else (np.asarray(b[0]), np.asarray(b[1]))


def _corners(lo, hi):
    return np.array([[x, y] for x in (lo[0], hi[0]) for y in (lo[1], hi[1])], np.float64)


def _rot2(yaw):
    c, s = np.cos(yaw), np.sin(yaw)
    return np.array([[c, -s], [s, c]])


def object_boxes(obj, catalog):
    """[(4, 2) corner arrays in the lot frame] covering one lot object."""
    out = []
    R = _rot2(obj.yaw)
    base = obj.pos[:2]
    if obj.kind == "shape":
        box = _shape_box(catalog, obj.ref) if catalog is not None else None
        if box is None:
            h = DEFAULT_SIZE / 2
            box = (np.array([-h, -h, 0]), np.array([h, h, 0]))
        out.append(base + (_corners(box[0] * obj.scale, box[1] * obj.scale) @ R.T))
    elif obj.kind == "prefab":
        found = False
        for o in prefab_objects(catalog, obj.ref):
            if not o.get("shapeName"):
                continue
            box = _shape_box(catalog, o["shapeName"])
            if box is None:
                continue
            c = _corners(box[0], box[1]) * np.asarray(o["scale"][:2])
            # rows of o["rotation"] are its local axes in the prefab frame
            local = c @ o["rotation"][:2, :2] + np.asarray(o["position"][:2])
            out.append(base + (local * obj.scale) @ R.T)
            found = True
        if not found:
            h = DEFAULT_SIZE / 2
            out.append(base + _corners(np.array([-h, -h]), np.array([h, h])) @ R.T)
    else:
        out.append(base + _corners(np.array([-1.0, -1.0]), np.array([1.0, 1.0])))
    return out


def footprint(template, catalog=None):
    """(xmin, ymin, xmax, ymax) of a template in its lot frame."""
    if template.footprint is not None:
        return template.footprint
    pts = [c for o in template.objects for c in object_boxes(o, catalog)]
    if not pts:
        h = DEFAULT_SIZE / 2
        return (-h, -h, h, h)
    p = np.vstack(pts)
    return (float(p[:, 0].min()), float(p[:, 1].min()), float(p[:, 0].max()), float(p[:, 1].max()))


def _wrap(kind, ref, catalog, yaw_offset):
    """One shape or prefab as a template centred on its footprint, front turned by yaw_offset."""
    obj = LotObject(kind, ref, np.zeros(3), np.radians(yaw_offset))
    t = LotTemplate(name=prefab_stem(ref) if kind == "prefab" else
                    ref if kind == "forest_item" else os.path.basename(ref).rsplit(".", 1)[0],
                    objects=[obj], roles=())
    x0, y0, x1, y1 = footprint(t, catalog)
    obj.pos = np.array([-(x0 + x1) / 2, -(y0 + y1) / 2, 0.0])
    t.footprint = None
    return t


def resolve_lot(ref, catalog=None, yaw_offset=0.0, forest_items=False):
    """LotTemplate for a field value: a lot template name (built in or in the asset library), a prefab
    path or a shape path; None if unknown. With forest_items, a name that is no lot template but a
    forest item of the asset library is wrapped too (Props)."""
    ref = str(ref or "").strip()
    if not ref:
        return None
    if is_prefab_path(ref):
        return _wrap("prefab", ref, catalog, yaw_offset)
    if ref.lower().endswith((".dae", ".cdae")) or "/" in ref:
        return _wrap("shape", ref, catalog, yaw_offset)
    t = builtin_templates().get(ref)
    if t is None and catalog is not None:
        a = catalog.find("lot", ref)
        if a is not None and not a.meta.get("builtin"):
            try:
                t = template_from_dict(json.loads(_read(catalog, a.vpath)), a.vpath)
            except Exception:
                t = None
    if t is None and forest_items and catalog is not None and catalog.find("forest_item", ref) is not None:
        t = _wrap("forest_item", ref, catalog, yaw_offset)
    return t


def expand(template, catalog=None):
    """
    Placed primitives in the lot frame: [{"kind": "shape" | "forest_item", "ref", "pos" (3),
    "rotation" (3x3 rows = local axes), "scale" (3)}], prefabs expanded (for previews and the
    Expand Prefabs export).
    """
    out = []
    for o in template.objects:
        c, s = np.cos(o.yaw), np.sin(o.yaw)
        R = np.array([[c, s, 0.0], [-s, c, 0.0], [0.0, 0.0, 1.0]])     # rows: local axes in the lot frame
        if o.kind == "prefab":
            for q in prefab_objects(catalog, o.ref):
                if not q.get("shapeName"):
                    continue
                out.append({"kind": "shape", "ref": q["shapeName"],
                            "pos": o.pos + R.T @ (np.asarray(q["position"]) * o.scale),
                            "rotation": q["rotation"] @ R, "scale": np.asarray(q["scale"]) * o.scale})
        else:
            out.append({"kind": o.kind, "ref": o.ref, "pos": o.pos.copy(), "rotation": R,
                        "scale": np.full(3, o.scale)})
    return out
