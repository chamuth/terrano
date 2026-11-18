"""
Import the user's own resources into the project (<project>/assets/), in BeamNG's own formats so the
catalog reads them like game content. Paths inside them use the terrano_project/ prefix; a new level
copies the folder into art/terrano/ and rewrites the prefix.

- Models: a .dae plus the textures its effects reference -> assets/shapes/<name>/, with a
  main.materials.json defining one Material per Collada material (mapTo = the dae material name).
- Terrain materials: detail maps (base colour, normal, roughness, AO, height) -> assets/terrains/<name>/,
  defined by cloning a known-good TerrainMaterial ("based on") and swapping in the detail textures and a
  generated solid base colour.
- Forest items: a TSForestItemData for any shape (project or game) in assets/forest/managedItemData.json.
"""
import copy
import json
import os
import re
import shutil
import uuid

import numpy as np
from PIL import Image

from src.assets.vfs import PROJECT_PREFIX

TERRAIN_MAPS = ("baseColor", "normal", "roughness", "ao", "height")


def safe_name(text):
    s = re.sub(r"[^A-Za-z0-9_]+", "_", str(text).strip()).strip("_")
    return s or "asset"


def project_vpath(*parts):
    return "/" + PROJECT_PREFIX + "/".join(p.strip("/") for p in parts)


def _assets(project_dir, *parts):
    if not project_dir:
        raise ValueError("Save the project first: imported assets live in the project folder.")
    d = os.path.join(project_dir, "assets", *parts)
    os.makedirs(d, exist_ok=True)
    return d


def _read_json(path):
    if os.path.exists(path):
        with open(path, encoding="utf-8-sig") as f:
            return json.load(f)
    return {}


def _write_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def import_model(project_dir, dae_path, name=None):
    """Copy a .dae and its textures into the project. Returns (shape vpath, [material names], [warnings])."""
    from src.assets.collada import parse_collada
    name = safe_name(name or os.path.splitext(os.path.basename(dae_path))[0])
    with open(dae_path, "rb") as f:
        data = f.read()
    model = parse_collada(data)
    if not model.parts:
        raise ValueError("No geometry found in the .dae.")
    out = _assets(project_dir, "shapes", name)
    shutil.copy2(dae_path, os.path.join(out, name + ".dae"))
    src_dir = os.path.dirname(os.path.abspath(dae_path))
    warnings = []
    mats = {}
    for part in model.parts:
        if part.material in mats:
            continue
        tex_vpath = None
        if part.image:
            img = part.image.replace("\\", "/")
            if re.match(r"^/[A-Za-z]:/", img):
                img = img[1:]
            cand = img if os.path.isabs(img) else os.path.join(src_dir, img)
            if not os.path.exists(cand):        # exporters often write absolute paths from another machine
                cand = os.path.join(src_dir, os.path.basename(img))
            if os.path.exists(cand):
                fname = os.path.basename(cand)
                shutil.copy2(cand, os.path.join(out, fname))
                tex_vpath = project_vpath("shapes", name, fname)
            else:
                warnings.append(f"Texture not found for material '{part.material}': {part.image}")
        stage = {"baseColorMap": tex_vpath} if tex_vpath else {
            "baseColorFactor": [float(c) for c in part.color[:3]] + [1.0]}
        mat = {"name": part.material, "mapTo": part.material, "class": "Material",
               "persistentId": str(uuid.uuid4()), "Stages": [stage, {}, {}, {}]}
        if tex_vpath:
            try:
                im = Image.open(os.path.join(out, os.path.basename(tex_vpath)))
                if "A" in im.getbands() and np.asarray(im.getchannel("A")).min() < 128:
                    mat.update({"alphaTest": True, "alphaRef": 100, "doubleSided": True})
            except Exception:
                pass
        mats[part.material] = mat
    _write_json(os.path.join(out, "main.materials.json"), mats)
    return project_vpath("shapes", name, name + ".dae"), list(mats), warnings


def import_terrain_material(project_dir, name, maps, base_def, groundmodel=None):
    """
    maps: {"baseColor"|"normal"|"roughness"|"ao"|"height": image path}; base_def: TerrainMaterial dict to
    clone (e.g. catalog.definition of the template's Grass). Returns the material name.
    """
    name = safe_name(name)
    if not maps.get("baseColor"):
        raise ValueError("A base colour map is required.")
    out = _assets(project_dir, "terrains", name)
    obj = copy.deepcopy(base_def) if base_def else {}
    obj.update({"internalName": name, "class": "TerrainMaterial", "persistentId": str(uuid.uuid4())})
    obj.pop("name", None)
    for kind in TERRAIN_MAPS:
        src = maps.get(kind)
        if not src:
            continue
        ext = os.path.splitext(src)[1].lower()
        fname = f"t_{name}_{kind}{ext}"
        shutil.copy2(src, os.path.join(out, fname))
        obj[f"{kind}DetailTex"] = project_vpath("terrains", name, fname)
    # Far-distance base colour: a solid tile of the detail texture's average colour
    img = Image.open(maps["baseColor"]).convert("RGB")
    img.thumbnail((256, 256))
    avg = tuple(int(v) for v in np.asarray(img, np.float32).reshape(-1, 3).mean(0))
    Image.new("RGB", (64, 64), avg).save(os.path.join(out, f"t_{name}_base_b.png"))
    obj["baseColorBaseTex"] = project_vpath("terrains", name, f"t_{name}_base_b.png")
    if groundmodel:
        obj["groundmodelName"] = groundmodel
    path = os.path.join(out, "main.materials.json")
    data = _read_json(path)
    data[f"{name}-{obj['persistentId']}"] = obj
    _write_json(path, data)
    return name


def add_forest_item(project_dir, name, shape_path, radius=0.5, annotation=""):
    """Define a forest item for a shape (a project or game .dae path). Returns the item name."""
    name = safe_name(name)
    out = _assets(project_dir, "forest")
    path = os.path.join(out, "managedItemData.json")
    data = _read_json(path)
    shape = shape_path if shape_path.startswith("/") else "/" + shape_path
    data[name] = {"name": name, "internalName": name, "class": "TSForestItemData",
                  "persistentId": str(uuid.uuid4()), "radius": float(radius), "shapeFile": shape}
    if annotation:
        data[name]["annotation"] = annotation
    _write_json(path, data)
    return name
