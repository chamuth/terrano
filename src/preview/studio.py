"""
Studio scenes for the Real preview: one object on a flat plot of ground under the level sky, drawn by the
same renderer as the level preview (PBR, sun shadows, sky light, AO, TAA). The Tree Editor's Real view
shows the tree it is editing this way: `tree_shape` turns an in-memory TreeModel into the renderer's
ShapeData (every detail level, its own material maps from the tree's slots, the autobillboard size), so
nothing has to be built or written first.
"""
import numpy as np

from src.preview import scene as ps
from src.preview.assets import MeshGroup, ShapeData, maps_from_definition

PLOT_SIZE = 160.0                       # m, the ground plot (the tree stands in its centre)
PLOT_COLOR = (88, 94, 66)               # base colour of the ground (a grassy soil, like stock base maps)
HUMAN = "levels/italy/art/shapes/buildings/human_scale_190.dae"


def tree_shape(model, doc, vfs, ref):
    """ShapeData of a TreeModel (z up, model space) with its slots' materials resolved in `vfs`."""
    from src.trees import materials
    out = ShapeData(ref)
    for size, meshes in model.lods:
        groups = []
        for m in meshes:
            f = np.asarray(m.faces, np.intp).reshape(-1)
            if not len(f):
                continue
            uv = np.asarray(m.uvs, np.float32)[f].copy()
            uv[:, 1] = 1.0 - uv[:, 1]                       # Collada v up -> GL rows, as _merge does
            groups.append(MeshGroup(m.material, np.asarray(m.positions, np.float32)[f],
                                    np.asarray(m.normals, np.float32)[f], uv, (0.6, 0.6, 0.6, 1.0)))
        if groups:
            out.lods.append((size, groups))
    if not out.lods:
        out.error = "no geometry"
        return out
    out.billboard = getattr(model, "billboard", None)
    slots = doc.get("materials") or {}
    defs = materials.material_defs(doc, {k: k for k in slots})
    out.materials = {k: maps_from_definition(d, None, vfs, k) for k, d in defs.items()} if vfs is not None else {}
    allp = np.concatenate([g.positions for g in out.lods[0][1]])
    mn, mx = allp.min(0), allp.max(0)
    out.bounds = (mn, mx)
    centre = (mn + mx) / 2.0
    out.centre_z = float(centre[2])
    out.radius = float(max(np.linalg.norm(allp - centre, axis=1).max(), 0.05))
    return out


def plot_terrain(catalog, material="Grass", size=PLOT_SIZE, n=33):
    mat = ps.terrain_material(catalog, material)[0] if catalog is not None else ps.TerrainMat(material)
    return ps.Terrain(size=size, heights=np.zeros((n, n), np.float32), layers=np.zeros((n, n), np.uint8),
                      materials=[mat], base_rgb=np.full((n, n, 3), PLOT_COLOR, np.uint8),
                      base_rough=np.full((n, n), 225, np.uint8))


def studio_scene(ref, terrain, sky="Afternoon", human_at=None):
    """A PreviewScene with `ref` standing in the middle of `terrain` (and the 1.9 m human scale figure
    `human_at` metres east of it)."""
    S = terrain.size
    sc = ps.PreviewScene(size=S, terrain=terrain, sky=ps.sky_params(sky))
    one = np.eye(3).reshape(1, 9)
    sc.instances = [ps.Instances(ref, np.array([[S / 2, S / 2, 0.0]]), one.copy(), np.ones((1, 3)), "forest")]
    if human_at:
        sc.instances.append(ps.Instances(HUMAN, np.array([[S / 2 + human_at, S / 2 - 1.0, 0.0]]), one.copy(),
                                         np.ones((1, 3)), "static"))
    sc.keys = {"terrain": ("studio", S, terrain.materials[0].name), "roads": "", "water": "", "grass": "",
               "ground_decals": ""}
    return sc
