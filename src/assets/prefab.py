"""
BeamNG prefabs: `.prefab.json` (NDJSON: a SimGroup, then one object per line, positions relative to the
prefab origin) and legacy `.prefab` (TorqueScript: `new Class(name) { key = "value"; ... };` blocks
inside a SimGroup). A mission places one with `{"class": "Prefab", "filename": ..., "position",
"rotationMatrix"}`; its objects keep their relative transforms.

`parse_prefab` reads both into plain dicts (class, shapeName / filename / type, position (3), rotation
(3x3, rows = local axes in world, as BeamNG's rotationMatrix), scale (3)); `prefab_shapes` lists the
shapes (nested prefabs expanded through a reader) for bounds and dependencies.
"""
import json
import re

import numpy as np

_TS_BLOCK = re.compile(r"new\s+(\w+)\s*\(\s*([^)]*)\)\s*\{", re.S)
_TS_FIELD = re.compile(r"(\w+)\s*(?:\[\s*\d+\s*\])?\s*=\s*\"([^\"]*)\"\s*;")
IDENTITY = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)


def _floats(v, n, default):
    if v is None:
        return list(default)
    if isinstance(v, str):
        v = v.replace(",", " ").split()
    try:
        out = [float(x) for x in v][:n]
    except (TypeError, ValueError):
        return list(default)
    return out + list(default[len(out):]) if len(out) < n else out


def _object(cls, fields):
    o = {"class": cls, "name": str(fields.get("name", "") or ""),
         "position": _floats(fields.get("position"), 3, (0.0, 0.0, 0.0)),
         "rotation": np.asarray(_floats(fields.get("rotationMatrix"), 9, IDENTITY), np.float64).reshape(3, 3),
         "scale": _floats(fields.get("scale"), 3, (1.0, 1.0, 1.0))}
    if isinstance(o["scale"], list) and len(o["scale"]) == 1:
        o["scale"] = o["scale"] * 3
    for k in ("shapeName", "filename", "fileName", "type", "material"):
        if fields.get(k):
            o["filename" if k == "fileName" else k] = str(fields[k])
    return o


def parse_prefab(text):
    """Objects of a prefab file (both formats), groups left out. Scale may be a number in JSON."""
    text = text.lstrip("﻿")
    objs = []
    if text.lstrip().startswith("{"):
        for line in text.splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                o = json.loads(line)
            except ValueError:
                continue
            if not isinstance(o, dict) or o.get("class") in (None, "SimGroup"):
                continue
            sc = o.get("scale")
            if isinstance(sc, (int, float)):
                o = dict(o, scale=[sc, sc, sc])
            objs.append(_object(o["class"], o))
        return objs
    matches = list(_TS_BLOCK.finditer(text))
    for i, m in enumerate(matches):
        cls = m.group(1)
        if cls == "SimGroup":
            continue
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        body = text[m.end():end]
        fields = dict(_TS_FIELD.findall(body))
        fields.setdefault("name", m.group(2).strip())
        objs.append(_object(cls, fields))
    return objs


def is_prefab_path(path):
    p = str(path).lower()
    return p.endswith(".prefab") or p.endswith(".prefab.json")


def prefab_stem(path):
    base = str(path).replace("\\", "/").rsplit("/", 1)[-1]
    low = base.lower()
    for ext in (".prefab.json", ".prefab"):
        if low.endswith(ext):
            return base[:-len(ext)]
    return base


def flatten(objects, read=None, depth=0):
    """
    Objects with nested prefabs expanded (read(path) -> text, or None to leave them out): each item is
    the object dict with `position`/`rotation` composed into the outer prefab's frame.
    """
    out = []
    for o in objects:
        if o["class"] == "Prefab" and o.get("filename"):
            if read is None or depth > 4:
                continue
            try:
                inner = parse_prefab(read(o["filename"]))
            except Exception:
                continue
            R = o["rotation"]
            p = np.asarray(o["position"], np.float64)
            s = np.asarray(o["scale"], np.float64)
            for q in flatten(inner, read, depth + 1):
                q = dict(q)
                q["position"] = list(p + R.T @ (np.asarray(q["position"]) * s))
                q["rotation"] = q["rotation"] @ R
                q["scale"] = list(np.asarray(q["scale"]) * s)
                out.append(q)
        else:
            out.append(o)
    return out


def prefab_shapes(objects):
    """Shape paths of TSStatic-like objects (after flatten())."""
    return sorted({o["shapeName"] for o in objects if o.get("shapeName")})
