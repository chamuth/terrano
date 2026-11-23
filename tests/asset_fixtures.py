"""Synthetic BeamNG install / user folder / project trees for the asset library tests."""
import json
import os
import zipfile

import numpy as np
from PIL import Image


def png_bytes(color=(120, 160, 80, 255), size=8):
    import io
    buf = io.BytesIO()
    Image.new("RGBA", (size, size), color).save(buf, "PNG")
    return buf.getvalue()


def make_dae(lods=((100, 1.0), (50, 1.0)), material="rock_mat", image="t_rock_b.png", up="Z_UP",
             translate=(0.0, 0.0, 0.0), collision=True):
    """BeamNG-style dae: base00/start01/<name>_a<detail> boxes (12 triangles each, scaled), a Colmesh."""
    geoms, nodes = [], []
    corners = np.array([[x, y, z] for x in (-.5, .5) for y in (-.5, .5) for z in (0, 1)], np.float32)
    quads = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    tris = []
    for a, b, c, d in quads:
        tris += [a, b, c, a, c, d]

    def geom(gid, scale):
        pos = " ".join(f"{v:g}" for v in (corners * scale).ravel())
        p = " ".join(f"{i} {k % 4}" for k, i in enumerate(tris))
        return f"""<geometry id="{gid}" name="{gid}"><mesh>
<source id="{gid}-pos"><float_array id="{gid}-pos-arr" count="24">{pos}</float_array>
<technique_common><accessor source="#{gid}-pos-arr" count="8" stride="3"/></technique_common></source>
<source id="{gid}-uv"><float_array id="{gid}-uv-arr" count="8">0 0 1 0 1 1 0 1</float_array>
<technique_common><accessor source="#{gid}-uv-arr" count="4" stride="2"/></technique_common></source>
<vertices id="{gid}-vtx"><input semantic="POSITION" source="#{gid}-pos"/></vertices>
<triangles material="{material}-material" count="12">
<input semantic="VERTEX" source="#{gid}-vtx" offset="0"/><input semantic="TEXCOORD" source="#{gid}-uv" offset="1" set="0"/>
<p>{p}</p></triangles></mesh></geometry>"""

    def inst(gid):
        return (f'<instance_geometry url="#{gid}"><bind_material><technique_common>'
                f'<instance_material symbol="{material}-material" target="#{material}-material"/>'
                f'</technique_common></bind_material></instance_geometry>')

    for detail, scale in lods:
        gid = f"box_a{detail}"
        geoms.append(geom(gid + "-mesh", scale))
        nodes.append(f'<node id="{gid}" name="{gid}">{inst(gid + "-mesh")}</node>')
    if collision:
        geoms.append(geom("colmesh-mesh", 5.0))
        col = f'<node id="collision-1" name="collision-1"><node id="Colmesh-1" name="Colmesh-1">{inst("colmesh-mesh")}</node></node>'
    else:
        col = ""
    t = " ".join(f"{v:g}" for v in translate)
    return f"""<?xml version="1.0" encoding="utf-8"?>
<COLLADA xmlns="http://www.collada.org/2005/11/COLLADASchema" version="1.4.1">
<asset><unit name="meter" meter="1"/><up_axis>{up}</up_axis></asset>
<library_images><image id="img0" name="img0"><init_from>{image}</init_from></image></library_images>
<library_effects><effect id="fx0"><profile_COMMON>
<newparam sid="img0-surface"><surface type="2D"><init_from>img0</init_from></surface></newparam>
<newparam sid="img0-sampler"><sampler2D><source>img0-surface</source></sampler2D></newparam>
<technique sid="common"><lambert><diffuse><texture texture="img0-sampler" texcoord="UVMap"/></diffuse></lambert></technique>
</profile_COMMON></effect></library_effects>
<library_materials><material id="{material}-material" name="{material}"><instance_effect url="#fx0"/></material></library_materials>
<library_geometries>{''.join(geoms)}</library_geometries>
<library_visual_scenes><visual_scene id="Scene" name="Scene">
<node id="base00" name="base00"><translate>{t}</translate><node id="start01" name="start01">{''.join(nodes)}</node>{col}</node>
</visual_scene></library_visual_scenes>
<scene><instance_visual_scene url="#Scene"/></scene></COLLADA>""".encode("utf-8")


def terrain_material(name, tex):
    return {"internalName": name, "class": "TerrainMaterial", "persistentId": f"pid-{name}",
            "baseColorDetailTex": tex, "baseColorBaseTex": tex, "groundmodelName": "GRASS"}


def write_zip(path, files):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data if isinstance(data, bytes) else json.dumps(data))


def ndjson_bytes(objs):
    return ("\n".join(json.dumps(o) for o in objs) + "\n").encode("utf-8")


def groundcover(name, material, types):
    """A GroundCover object like the game's: 8 type slots, unused ones all null."""
    slots = list(types) + [{"billboardUVs": None, "probability": None, "sizeMax": None}] * (8 - len(types))
    return {"name": name, "class": "GroundCover", "__parent": "vegetation", "material": material,
            "Types": slots, "maxElements": 1000, "radius": 50, "position": [1, 2, 3]}


def build_tree(root):
    """Create install/, user/ and project/ under root. Returns (install, user, project)."""
    install = os.path.join(root, "install")
    user = os.path.join(root, "user")
    project = os.path.join(root, "project")
    content = os.path.join(install, "content")

    # Common content: a texture the level's .link points at, a common material and forest item
    write_zip(os.path.join(content, "assets", "textures.zip"), {
        "assets/materials/rock/t_rock_b.png": png_bytes((128, 128, 128, 255)),
        "assets/materials/grass/t_grass_b.dds": png_bytes((90, 140, 60, 255)),   # (png bytes, .dds name)
    })
    write_zip(os.path.join(content, "art_shapes.zip"), {
        "art/shapes/common/main.materials.json": {
            "m_line_white": {"name": "m_line_white", "mapTo": "m_line_white", "class": "Material",
                             "Stages": [{"baseColorMap": "/assets/materials/rock/t_rock_b.png"}]}},
        "art/shapes/objects/rail.dae": make_dae(material="m_line_white"),
        "art/forest/managedItemData.json": {
            # common datablock pointing at a level's shape (like the game's douglas firs)
            "common_tree": {"name": "common_tree", "internalName": "common_tree", "class": "TSForestItemData",
                            "shapeFile": "/levels/lvl_a/art/shapes/rock/rock.dae"}},
    })
    # Official level lvl_a: terrain materials, a shape with its own material, a forest item, a .link
    write_zip(os.path.join(content, "levels", "lvl_a.zip"), {
        "levels/lvl_a/info.json": {"title": "A"},
        "levels/lvl_a/art/terrains/main.materials.json": {
            "Grass-x": terrain_material("Grass", "/assets/materials/grass/t_grass_b.png"),   # .png -> .dds alias
            "Rock-x": terrain_material("Rock", "t_rock_rel.png"),                            # relative path
            "lvl_aSet": {"name": "lvl_aSet", "class": "TerrainMaterialTextureSet", "baseTexSize": [2048, 2048],
                         "detailTexSize": [1024, 1024], "macroTexSize": [1024, 1024]}},
        "levels/lvl_a/art/terrains/t_rock_rel.png": png_bytes(),
        "levels/lvl_a/art/shapes/rock/rock.dae": make_dae(material="rock_mat"),
        "levels/lvl_a/art/shapes/rock/rock.cdae": b"binary",
        "levels/lvl_a/art/shapes/rock/t_rock_b.png.link": {"path": "/assets/materials/rock/t_rock_b.png"},
        "levels/lvl_a/art/shapes/rock/main.materials.json": {
            "rock_mat": {"name": "rock_mat", "mapTo": "rock_mat", "class": "Material",
                         "Stages": [{"baseColorMap": "t_rock_b.png"}]}},      # relative, via .link
        "levels/lvl_a/art/shapes/only_cdae.cdae": b"binary",
        "levels/lvl_a/art/forest/managedItemData.json": {
            "rock_item": {"name": "rock_item", "internalName": "rock_item", "class": "TSForestItemData",
                          "radius": 0.5, "shapeFile": "/levels/lvl_a/art/shapes/rock/rock.dae"}},
        # Decal instance type (DecalData) with a 2x2 atlas, and its material
        "levels/lvl_a/art/decals/managedDecalData.json": {
            "patch_d": {"name": "patch_d", "class": "DecalData", "material": "patch_mat", "size": 3,
                        "renderPriority": 40, "textureCoordCount": 3,
                        "textureCoords": [[0, 0, 0.5, 0.5], [0.5, 0, 0.5, 0.5], [0, 0.5, 0.5, 0.5],
                                          [0.5, 0.5, 0.5, 0.5]]}},
        "levels/lvl_a/art/decals/main.materials.json": {
            "patch_mat": {"name": "patch_mat", "mapTo": "unmapped_mat", "class": "Material", "translucent": True,
                          "Stages": [{"baseColorMap": "/assets/materials/rock/t_rock_b.png",
                                      "roughnessMap": "/assets/materials/rock/t_rock_b.png",
                                      "ambientOcclusionMap": "/assets/materials/grass/t_grass_b.png",
                                      "metallicFactor": 0.25}]}},
        "levels/lvl_a/art/road/main.materials.cs":
            'singleton Material(road_cs) { mapTo = "road_cs"; diffuseMap[0] = "levels/lvl_a/art/road/r.png"; };',
        # GroundCover presets live in mission files (NDJSON), with a billboard material of the level
        "levels/lvl_a/art/shapes/grass/main.materials.json": {
            "m_grass_a": {"name": "m_grass_a", "mapTo": "m_grass_a", "class": "Material",
                          "Stages": [{"baseColorMap": "/levels/lvl_a/art/shapes/grass/t_grass_bb.png"}]}},
        "levels/lvl_a/art/shapes/grass/t_grass_bb.png": png_bytes((70, 160, 50, 255)),
        "levels/lvl_a/main/MissionGroup/vegetation/items.level.json": ndjson_bytes([
            {"name": "vegetation", "class": "SimGroup", "__parent": "MissionGroup"},
            groundcover("meadow", "m_grass_a", [{"billboardUVs": [0, 0, 0.5, 0.5], "layer": "Grass",
                                                  "sizeMax": 0.8},
                                                 {"billboardUVs": [0.5, 0, 0.5, 0.5], "layer": "Dirt",
                                                  "sizeMax": 0.5}]),
            groundcover("pebbles", "m_grass_a", [{"shapeFilename": "/levels/lvl_a/art/shapes/rock/rock.dae",
                                                   "layer": "Rock"}]),
        ]),
    })
    # Template level also defines Grass (preferred over lvl_a by rank)
    write_zip(os.path.join(content, "levels", "template.zip"), {
        "levels/template/art/terrains/main.materials.json": {
            "Grass": terrain_material("Grass", "/assets/materials/grass/t_grass_b.png")},
        # Same GroundCover name as lvl_a: references are level-qualified
        "levels/template/main/MissionGroup/items.level.json": ndjson_bytes([
            groundcover("pebbles", "m_line_white", [{"billboardUVs": [0, 0, 1, 1], "layer": "Grass"}])]),
    })
    write_zip(os.path.join(install, "gameengine.zip"), {"core/art/water/foam.dds": png_bytes()})

    # A mod: its own level with a sign shape + material, a forest item, and an override of a game file
    write_zip(os.path.join(user, "mods", "repo", "signmod.zip"), {
        "levels/modlevel/art/shapes/sign/sign.dae": make_dae(material="sign_mat", lods=((80, 1.0),)),
        "levels/modlevel/art/shapes/sign/main.materials.json": {
            "sign_mat": {"name": "sign_mat", "mapTo": "sign_mat", "class": "Material",
                         "Stages": [{"baseColorMap": "/levels/modlevel/art/shapes/sign/t_sign.png"}]}},
        "levels/modlevel/art/shapes/sign/t_sign.png": png_bytes((200, 30, 30, 255)),
        "levels/modlevel/art/forest/managedItemData.json": {
            "mod_tree": {"name": "mod_tree", "internalName": "mod_tree", "class": "TSForestItemData",
                         "shapeFile": "/levels/modlevel/art/shapes/sign/sign.dae"}},
        "levels/modlevel/art/terrains/main.materials.json": {
            "ModDirt": terrain_material("ModDirt", "/levels/modlevel/art/shapes/sign/t_sign.png"),
            "Grass": terrain_material("Grass", "/levels/modlevel/art/shapes/sign/t_sign.png")},
        "assets/materials/rock/t_rock_b.png": png_bytes((255, 0, 0, 255)),    # overrides the game texture
        "vehicles/car/car.jbeam": b"{}",                                        # not indexed
    })
    # A user level folder
    lvl = os.path.join(user, "levels", "my_old_level", "art", "shapes")
    os.makedirs(lvl, exist_ok=True)
    with open(os.path.join(lvl, "hut.dae"), "wb") as f:
        f.write(make_dae(material="hut_mat"))

    os.makedirs(os.path.join(project, "assets"), exist_ok=True)
    return install, user, project
