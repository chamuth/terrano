"""
Write a TreeModel as a BeamNG-style Collada shape, laid out like the stock trees:

    base00
      bb_autobillboard25          (empty: the game bakes its own imposter below 25 px)
      start01
        <name>_a<size>            one node per detail level, its meshes bound to the materials
        Colmesh_<name>-1          collision (convex prism around the trunk)

Indexed triangles with POSITION / NORMAL / TEXCOORD / COLOR (wind weights), Z up, metres.
"""
import xml.etree.ElementTree as ET

import numpy as np


def _fmt(a):
    return " ".join(f"{v:.5g}" for v in np.asarray(a, np.float64).ravel())


def _source(parent, sid, data, params):
    src = ET.SubElement(parent, "source", id=sid)
    arr = ET.SubElement(src, "float_array", id=sid + "-array", count=str(data.size))
    arr.text = _fmt(data)
    tc = ET.SubElement(src, "technique_common")
    acc = ET.SubElement(tc, "accessor", source="#" + sid + "-array", count=str(len(data)),
                        stride=str(len(params)))
    for p in params:
        ET.SubElement(acc, "param", name=p, type="float")


def _geometry(lib, gid, meshes, mat_id):
    """One geometry with a <triangles> block per mesh (material), sharing its vertex sources."""
    geom = ET.SubElement(lib, "geometry", id=gid, name=gid)
    m = ET.SubElement(geom, "mesh")
    _source(m, gid + "-positions", np.concatenate([x.positions for x in meshes]), "XYZ")
    _source(m, gid + "-normals", np.concatenate([x.normals for x in meshes]), "XYZ")
    _source(m, gid + "-map", np.concatenate([x.uvs for x in meshes]), "ST")
    _source(m, gid + "-colors", np.concatenate([x.colors for x in meshes]), "RGBA")
    verts = ET.SubElement(m, "vertices", id=gid + "-vertices")
    ET.SubElement(verts, "input", semantic="POSITION", source=f"#{gid}-positions")
    base = 0
    for mesh in meshes:
        tris = ET.SubElement(m, "triangles", material=mat_id[mesh.material], count=str(len(mesh.faces)))
        ET.SubElement(tris, "input", semantic="VERTEX", source=f"#{gid}-vertices", offset="0")
        ET.SubElement(tris, "input", semantic="NORMAL", source=f"#{gid}-normals", offset="0")
        ET.SubElement(tris, "input", semantic="TEXCOORD", source=f"#{gid}-map", offset="0", set="0")
        ET.SubElement(tris, "input", semantic="COLOR", source=f"#{gid}-colors", offset="0", set="0")
        ET.SubElement(tris, "p").text = " ".join(str(int(i)) for i in (mesh.faces + base).ravel())
        base += len(mesh.positions)


def _node(parent, name):
    n = ET.SubElement(parent, "node", id=name, name=name, type="NODE")
    ET.SubElement(n, "matrix", sid="transform").text = "1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1"
    return n


def _instance(node, gid, material_ids):
    ig = ET.SubElement(node, "instance_geometry", url="#" + gid, name=node.get("name"))
    tc = ET.SubElement(ET.SubElement(ig, "bind_material"), "technique_common")
    for mid in material_ids:
        im = ET.SubElement(tc, "instance_material", symbol=mid, target="#" + mid)
        ET.SubElement(im, "bind_vertex_input", semantic="UVMap", input_semantic="TEXCOORD", input_set="0")


def dae_bytes(model, name, materials, collision_material="bark", tool="Terrano tree generator"):
    """materials: {material slot: BeamNG material name} (`collision_material` is required: the
    collision binds it). No bb_autobillboard node when `model.billboard` is None."""
    root = ET.Element("COLLADA", xmlns="http://www.collada.org/2005/11/COLLADASchema", version="1.4.1")
    asset = ET.SubElement(root, "asset")
    ET.SubElement(ET.SubElement(asset, "contributor"), "authoring_tool").text = tool
    ET.SubElement(asset, "unit", name="meter", meter="1")
    ET.SubElement(asset, "up_axis").text = "Z_UP"

    used = sorted({m.material for _s, meshes in model.lods for m in meshes} | {collision_material})
    effects = ET.SubElement(root, "library_effects")
    mats = ET.SubElement(root, "library_materials")
    mat_id = {}
    for key in used:
        bname = materials[key]
        mid = bname + "-material"
        mat_id[key] = mid
        eff = ET.SubElement(effects, "effect", id=bname + "-effect")
        tech = ET.SubElement(ET.SubElement(eff, "profile_COMMON"), "technique", sid="common")
        lam = ET.SubElement(tech, "lambert")
        ET.SubElement(ET.SubElement(lam, "diffuse"), "color", sid="diffuse").text = "0.8 0.8 0.8 1"
        m = ET.SubElement(mats, "material", id=mid, name=bname)
        ET.SubElement(m, "instance_effect", url=f"#{bname}-effect")

    geoms = ET.SubElement(root, "library_geometries")
    scenes = ET.SubElement(root, "library_visual_scenes")
    vs = ET.SubElement(scenes, "visual_scene", id="Scene", name="Scene")
    base = _node(vs, "base00")
    if model.billboard is not None:
        _node(base, f"bb_autobillboard{model.billboard}")
    start = _node(base, "start01")
    for size, meshes in model.lods:
        node = _node(start, f"{name}_a{size}")
        gid = f"{name}_a{size}-mesh"
        _geometry(geoms, gid, meshes, mat_id)
        _instance(node, gid, [mat_id[x.material] for x in meshes])
    if model.collision is not None:            # Tree generator's Collision "None": no Colmesh
        col = _node(start, f"Colmesh_{name}-1")
        gid = f"Colmesh_{name}-mesh"
        _geometry(geoms, gid, [model.collision], mat_id)
        _instance(col, gid, [mat_id[collision_material]])
    ET.SubElement(ET.SubElement(root, "scene"), "instance_visual_scene", url="#Scene")
    ET.indent(root, "  ")
    return b'<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(root, encoding="utf-8")
