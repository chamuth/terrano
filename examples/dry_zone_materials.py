"""
Terrain materials for the Sri Lankan Dry Zone example, made from photo-scanned ground textures (ambientCG,
Poly Haven and Poliigon sets in a local texture library, `TERRANO_TEXTURES`, default D:/textures).

Each material is imported into the project like File > Import Asset > Terrain Material does
(`project_assets.import_terrain_material`): the colour photo becomes a neutral-grey detail overlay and its
average colour the base map, plus a DirectX normal map and a roughness map, all 1024 px (the size BeamNG's
terrain texture arrays use). Without the library the materials already in the project are kept.

    dz_red_earth      ambientCG Ground078      bare red laterite: jeep tracks, eroded patches   DIRT
    dz_park_road      ambientCG Pathway004     orange gravel of the park roads                   GRAVEL
    dz_savanna        ambientCG Ground068      grass worn through to red soil: the open plains   GRASS
    dz_scrub          ambientCG Ground047      dry scrub floor, dust with green tufts             DIRT
    dz_leaf_litter    ambientCG Ground042      leaf litter under the jungle                       FOREST_FLOOR
    dz_sand           ambientCG Ground025      sandy flats and river sand                         SAND
    dz_villu_grass    ambientCG Grass004       short green grass around the tanks and villus      GRASS
    dz_tank_mud       Poly Haven brown_mud_02  tank beds and drying shores                        MUD
    dz_muddy_track    Poly Haven muddy_tracks  rutted mud wallows on the tracks                   MUD
    dz_granite        Poliigon RockGrey016     the gneiss of the inselbergs                       ROCK
    dz_rubble         ambientCG Rocks007       weathered rubble below the rock faces              ROCKYDIRT
"""
import os
import shutil
import tempfile
import uuid

import numpy as np
from PIL import Image
from scipy import ndimage

from src.assets import project_assets as pa

LIBRARY = os.environ.get("TERRANO_TEXTURES", "D:/textures")
PX = 1024

# The template level's Grass (common-content macro maps), without its level-specific base maps; the
# importer fills in the detail maps and a base colour
BASE_DEF = {
    "class": "TerrainMaterial",
    "baseColorDetailStrength": [0.55, 0.3],
    "baseColorMacroStrength": [0.05, 0.12],
    "baseColorMacroTex": "/assets/materials/terrain/soil/macro_clumply/t_macro_clumpy_b.png",
    "baseColorMacroTexSize": 64,
    "macroDistances": [0, 10, 100, 3000],
    "normalDetailStrength": [0.8, 0.2],
    "normalMacroStrength": [0.2, 0.4],
    "normalMacroTex": "/assets/materials/terrain/soil/macro_clumply/t_macro_clumpy_nm.png",
    "normalMacroTexSize": 64,
    "roughnessDetailStrength": [0.3, 0.3],
    "roughnessMacroStrength": [0.15, 0.8],
    "roughnessMacroTex": "/assets/materials/terrain/soil/macro_clumply/t_macro_clumpy_r.png",
    "roughnessMacroTexSize": 64,
    "aoMacroTex": "/assets/materials/terrain/soil/macro_clumply/t_macro_clumpy_ao.png",
    "aoMacroTexSize": 64,
    "heightMacroTex": "/assets/materials/terrain/soil/macro_clumply/t_macro_clumpy_h.png",
    "heightMacroTexSize": 64,
}


def _acg(name):
    d = os.path.join(LIBRARY, f"{name}_2K-JPG_")
    return {"color": d + "Color.jpg", "normal_dx": d + "NormalDX.jpg", "rough": d + "Roughness.jpg"}


def _ph(name):
    d = os.path.join(LIBRARY, "textures", name + "_")
    maps = {"color": d + "diff_4k.jpg", "height": d + "disp_4k.png"}
    if os.path.isfile(d + "rough_4k.jpg"):      # some sets only have an EXR roughness
        maps["rough"] = d + "rough_4k.jpg"
    return maps


def _pg(folder, stem):
    d = os.path.join(LIBRARY, "Poliigon Textures - Rock", folder, stem + "_")
    return {"color": d + "COL_VAR1_6K.jpg", "normal_gl": d + "NRM_6K.jpg", "gloss": d + "GLOSS_6K.jpg"}


# name: (maps, ground model)
MATERIALS = {
    "dz_red_earth": (_acg("Ground078"), "DIRT"),
    "dz_park_road": (_acg("Pathway004"), "GRAVEL"),
    "dz_savanna": (_acg("Ground068"), "GRASS"),
    "dz_scrub": (_acg("Ground047"), "DIRT"),
    "dz_leaf_litter": (_acg("Ground042"), "FOREST_FLOOR"),
    "dz_sand": (_acg("Ground025"), "SAND"),
    "dz_villu_grass": (_acg("Grass004"), "GRASS"),
    "dz_tank_mud": (_ph("brown_mud_02"), "MUD"),
    "dz_muddy_track": (_ph("muddy_tracks"), "MUD"),
    "dz_granite": (_pg("RockGrey 016", "RockGrey016"), "ROCK"),
    "dz_rubble": (_acg("Rocks007"), "ROCKYDIRT"),
}


# Base colours set by hand where the photo's average misses the look: laterite is a warmer red-orange than
# the scanned dirt (orange tracks, red cut banks), the savanna greener after the monsoon
BASE_COLORS = {"dz_savanna": (98, 94, 52), "dz_red_earth": (172, 102, 58), "dz_park_road": (164, 104, 60), "dz_muddy_track": (104, 62, 36)}


def _square(img):
    """A tileable texture as a 1024 px square: 2:1 sets are stacked (they tile), others resized."""
    w, h = img.size
    if w == 2 * h:
        sq = Image.new(img.mode, (w, w))
        sq.paste(img, (0, 0))
        sq.paste(img, (0, h))
        img = sq
    return img.resize((PX, PX), Image.LANCZOS)


def _normal_from_height(path, strength=6.0):
    """A DirectX normal map from a height map (Poly Haven's normals are EXR)."""
    img = Image.open(path)
    img = img.convert("I").convert("F") if img.mode.startswith("I") else img.convert("F")
    h = np.asarray(_square(img), np.float32)
    h = (h - h.min()) / max(float(np.ptp(h)), 1e-6)
    h = ndimage.gaussian_filter(h, 0.7, mode="wrap")
    gx = (np.roll(h, -1, 1) - np.roll(h, 1, 1)) * 0.5 * strength
    gy = (np.roll(h, -1, 0) - np.roll(h, 1, 0)) * 0.5 * strength
    n = np.stack([-gx, gy, np.ones_like(h)], -1)     # +y down the image: DirectX green
    n /= np.linalg.norm(n, axis=-1, keepdims=True)
    return Image.fromarray(((n * 0.5 + 0.5) * 255).round().astype(np.uint8))


def _prepare(maps, tmp, name):
    out = {}
    col = _square(Image.open(maps["color"]).convert("RGB"))
    out["baseColor"] = os.path.join(tmp, f"{name}_b.jpg")
    col.save(out["baseColor"], quality=90)
    if "normal_dx" in maps:
        nm = _square(Image.open(maps["normal_dx"]).convert("RGB"))
    elif "normal_gl" in maps:
        r, g, b = _square(Image.open(maps["normal_gl"]).convert("RGB")).split()
        nm = Image.merge("RGB", (r, g.point(lambda v: 255 - v), b))
    else:
        nm = _normal_from_height(maps["height"])
    out["normal"] = os.path.join(tmp, f"{name}_nm.jpg")
    nm.save(out["normal"], quality=95)
    if "rough" in maps:
        rough = _square(Image.open(maps["rough"]).convert("L"))
    elif "gloss" in maps:
        rough = _square(Image.open(maps["gloss"]).convert("L")).point(lambda v: 255 - v)
    else:                                       # wet mud: glossier in the dark hollows
        lum = np.asarray(col.convert("L"), np.float32) / 255.0
        rough = Image.fromarray(np.clip(140 + 160 * (lum - lum.mean()), 60, 230).astype(np.uint8))
    out["roughness"] = os.path.join(tmp, f"{name}_r.jpg")
    rough.save(out["roughness"], quality=90)
    return out


def available():
    return all(os.path.isfile(p) for maps, _gm in MATERIALS.values() for p in maps.values())


def import_all(project_dir, progress=print):
    """(Re)import every material into the project; returns the names (kept as they are without the library)."""
    if not available():
        if progress:
            progress(f"    texture library not found at {LIBRARY}: keeping the project's terrain materials")
        return list(MATERIALS)
    root = os.path.join(project_dir, "assets", "terrains")
    for name in MATERIALS:
        shutil.rmtree(os.path.join(root, name), ignore_errors=True)
    with tempfile.TemporaryDirectory() as tmp:
        for name, (maps, gm) in MATERIALS.items():
            files = _prepare(maps, tmp, name)
            pid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"terrano/examples/dry_zone/{name}"))
            pa.import_terrain_material(project_dir, name, files, dict(BASE_DEF), gm, persistent_id=pid)
            if name in BASE_COLORS:
                Image.new("RGB", (64, 64), BASE_COLORS[name]).save(
                    os.path.join(root, name, f"t_{name}_base_b.png"))
            if progress:
                progress(f"    terrain material {name} ({gm})")
    return list(MATERIALS)
