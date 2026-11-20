"""
Material slots of a tree. Generators name a slot ("bark", "leaves", "leaves_distant", or any slot the
user adds); each slot becomes one BeamNG material `trn_<tree>_<uid>_<slot>` whose maps come from:

    {"source": "stock", "set": "<prefix under assets/materials/tree/>"}     common content, always loaded
    {"source": "catalog", "material": name, "maps": {...}, "origin": ...}  any material in the library
    {"source": "import", "maps": {...}}                                    images copied into the project

plus "kind" ("bark" | "leaf"), "tint" ("#rrggbb"), "color" (species colour factor), "alphaRef" and, for
leaf slots, "cards" (the sprays of the atlas, measured by make_cards; stock sets use cards.json).
Catalog and imported maps are stored in the slot when picked, so building needs no asset library.
"""
import hashlib
import os
import shutil
import uuid

from src.trees.species import SPECIES, cards as species_cards, texture_paths

MAP_KEYS = ("baseColorMap", "normalMap", "roughnessMap", "ambientOcclusionMap", "opacityMap")
IMPORT_DIR = ("textures", "terrano_trees")
COMMON_PREFIXES = ("assets/", "art/", "core/")


def tint(value):
    """'#rrggbb' -> (r, g, b) in 0..1 (white on bad input)."""
    try:
        v = str(value).lstrip("#")
        return tuple(int(v[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    except (ValueError, IndexError):
        return (1.0, 1.0, 1.0)


def stock_sets():
    """[(label, prefix, kind)] of the common-content texture sets the species use."""
    out, seen = [], set()
    for sp in SPECIES.values():
        for prefix, kind, label in ((sp.bark, "bark", "bark"), (sp.leaves, "leaf", "leaves"),
                                    (sp.distant, "leaf", "distant leaves")):
            if prefix and prefix not in seen:
                seen.add(prefix)
                out.append((f"{sp.label} {label}", prefix, kind))
    return out


def default_slots(species_key, leaf_tint="#ffffff", bark_tint="#ffffff"):
    sp = SPECIES.get(species_key) or SPECIES["oak"]
    out = {"bark": {"source": "stock", "set": sp.bark, "kind": "bark", "tint": bark_tint,
                    "color": list(sp.bark_color)},
           "leaves": {"source": "stock", "set": sp.leaves, "kind": "leaf", "tint": leaf_tint,
                      "color": list(sp.leaf_color), "alphaRef": sp.leaf_alpha_ref}}
    if sp.distant:
        out["leaves_distant"] = {"source": "stock", "set": sp.distant, "kind": "leaf", "tint": leaf_tint,
                                 "color": list(sp.leaf_color), "alphaRef": 80, "distant": True}
    return out


def plain_slot(kind="fruit", color=(1.0, 1.0, 1.0)):
    """A slot without textures: the material's colour factor only (fruits, until textures are picked)."""
    return {"source": "import", "kind": kind, "maps": {}, "tint": "#ffffff", "color": [float(c) for c in color]}


def slot_aspect(slot):
    """Height / width of a bark slot's colour texture (stock sets known, imported ones measured)."""
    if slot.get("aspect"):
        return float(slot["aspect"])
    if slot.get("source") == "stock":
        for sp in SPECIES.values():
            if slot.get("set") == sp.bark:
                return float(sp.bark_aspect)
        return 4.0
    return 1.0


def _image_aspect(path_or_image):
    try:
        from PIL import Image
        im = path_or_image if hasattr(path_or_image, "size") else Image.open(path_or_image)
        w, h = im.size
        return round(h / max(w, 1), 3)
    except Exception:
        return None


def maps(slot):
    """Stage maps {key: path} of a slot."""
    if slot.get("source") == "stock":
        return texture_paths(slot.get("set", ""), opacity=slot.get("kind") == "leaf")
    return {k: v for k, v in (slot.get("maps") or {}).items() if v}


def cards_for(doc, slot_name):
    """The leaf cards of a slot: measured cards stored in the slot, else the stock set's cards.json."""
    slot = (doc.get("materials") or {}).get(slot_name) or {}
    if slot.get("cards"):
        return slot["cards"]
    if slot.get("source") == "stock":
        for sp in SPECIES.values():
            if slot.get("set") in (sp.leaves, sp.distant):
                return species_cards(sp.key)
    return species_cards("__none__")         # the whole texture as one card


def card_overrides(slot):
    return {int(k): v for k, v in (slot.get("card_overrides") or {}).items()}


def material_defs(doc, names):
    """BeamNG material definitions {name: def} for every slot ({slot: material name} in `names`)."""
    out = {}
    for slot_name, slot in (doc.get("materials") or {}).items():
        name = names[slot_name]
        stage = dict(maps(slot))
        factor = [round(a * b, 4) for a, b in zip(slot.get("color", (1, 1, 1)), tint(slot.get("tint")))] + [1.0]
        stage["baseColorFactor"] = factor
        if slot.get("kind") == "leaf":
            if slot.get("source") == "stock" and not slot.get("distant"):
                stage["normalMapStrength"] = 0.5
            m = {"name": name, "mapTo": name, "class": "Material", "Stages": [stage, {}, {}, {}],
                 "alphaRef": int(slot.get("alphaRef", 90)), "alphaTest": True, "doubleSided": True,
                 "invertBackFaceNormals": True, "subSurface": True, "subSurfaceIntensity": 1,
                 "translucentBlendOp": "None", "annotation": "NATURE", "groundType": "LEAVES_THIN",
                 "version": 1.5}
            if slot.get("distant"):
                m["dynamicCubemap"] = True
        else:
            m = {"name": name, "mapTo": name, "class": "Material", "Stages": [stage, {}, {}, {}],
                 "annotation": "NATURE", "groundType": "LEAVES_THIN" if slot.get("kind") == "fruit" else "WOOD",
                 "version": 1.5}
        m["persistentId"] = str(uuid.uuid5(uuid.NAMESPACE_URL, "terrano-tree/" + name))
        out[name] = m
    return out


def is_common(slot):
    """True when every map lives in common content (always loaded by the game)."""
    if slot.get("source") == "stock":
        return True
    for p in maps(slot).values():
        p = str(p).lstrip("/").lower()
        if not (p.startswith(COMMON_PREFIXES) or p.startswith("terrano_project/")):
            return False
    return True


# ---------------------------------------------------------------------------------------------
# Catalog materials and imported images (used by the editor, which has the asset library)
# ---------------------------------------------------------------------------------------------

def from_catalog(catalog, name, kind="leaf"):
    """A slot from a catalog material's definition (its first stage's maps and alpha settings)."""
    asset = catalog.find("material", name)
    if asset is None:
        return None
    d = catalog.definition(asset) or {}
    stages = d.get("Stages") or d.get("stages") or [{}]
    st = stages[0] if stages and isinstance(stages[0], dict) else {}
    from src.assets.catalog import _resolve_rel
    found = {}
    for key, alts in (("baseColorMap", ("baseColorMap", "colorMap", "diffuseMap")),
                      ("normalMap", ("normalMap",)), ("roughnessMap", ("roughnessMap",)),
                      ("ambientOcclusionMap", ("ambientOcclusionMap", "aoMap")),
                      ("opacityMap", ("opacityMap",))):
        for k in alts:
            v = st.get(k) or d.get(k)
            if v:
                found[key] = "/" + _resolve_rel(str(v), asset.vpath).lstrip("/")
                break
    slot = {"source": "catalog", "material": name, "kind": kind, "maps": found, "tint": "#ffffff",
            "color": [1.0, 1.0, 1.0], "origin": asset.source_label, "mod": bool(asset.is_mod)}
    if found.get("baseColorMap") and kind != "leaf":
        try:
            from src.assets.textures import load_texture
            a = _image_aspect(load_texture(catalog.vfs, found["baseColorMap"].lstrip("/"), 4096))
            if a:
                slot["aspect"] = a
        except Exception:
            pass
    if kind == "leaf":
        slot["alphaRef"] = int(d.get("alphaRef", 90) or 90)
    return slot


def import_images(project_dir, tree_name, slot_name, files, kind="leaf"):
    """Copy images {map key: file path} into the project; returns a slot with project paths."""
    from src.assets.project_assets import project_vpath, safe_name
    folder = os.path.join(project_dir, "assets", *IMPORT_DIR, safe_name(tree_name))
    os.makedirs(folder, exist_ok=True)
    suffix = {"baseColorMap": "_b.color", "normalMap": "_nm.normal", "roughnessMap": "_r.data",
              "ambientOcclusionMap": "_ao.data", "opacityMap": "_o.data"}
    out = {}
    for key, path in files.items():
        if not path:
            continue
        ext = os.path.splitext(path)[1].lower() or ".png"
        fname = f"{safe_name(slot_name)}{suffix.get(key, '_' + key)}{ext}"
        shutil.copyfile(path, os.path.join(folder, fname))
        out[key] = project_vpath(*IMPORT_DIR, safe_name(tree_name), fname)
    slot = {"source": "import", "kind": kind, "maps": out, "tint": "#ffffff", "color": [1.0, 1.0, 1.0]}
    if kind == "leaf":
        slot["alphaRef"] = 90
    elif files.get("baseColorMap"):
        a = _image_aspect(files["baseColorMap"])
        if a:
            slot["aspect"] = a
    return slot


def measure_cards(image, overrides=None):
    """Cards of a leaf atlas from its opacity (PIL image: the opacity map, or a colour map's alpha)."""
    from src.trees.make_cards import measure
    if image.mode in ("RGBA", "LA"):
        image = image.getchannel("A")
    return measure(image, overrides)


def file_key(path):
    try:
        st = os.stat(path)
        return hashlib.sha1(f"{path}|{st.st_mtime}|{st.st_size}".encode()).hexdigest()[:12]
    except OSError:
        return ""
