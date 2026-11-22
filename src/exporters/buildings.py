"""
Buildings export: lots as BeamNG prefabs, driveways as DecalRoads, pads in the terrain layer map.

Each lot template used is written once as `art/terrano/prefabs/<template>.prefab.json` (a SimGroup, then
its objects relative to the lot origin, as BeamNG's prefab files are) and every lot becomes a mission
`Prefab` object placed at its pad (position + rotationMatrix). A template object that names a stock
prefab stays a nested Prefab; forest items go to the level's forest. With `expand` the lots' objects are
written as plain TSStatics instead (prefabs expanded through the asset library).
"""
import json
import os
import re
import uuid
from dataclasses import dataclass, field

import numpy as np

PREFAB_DIR = ("art", "terrano", "prefabs")
DRIVEWAY_PRIORITY = 13          # under every road surface (A 10 / B 11 / C 12)


@dataclass
class BuildingExport:
    objects: list = field(default_factory=list)       # mission objects (Prefab / TSStatic / DecalRoad)
    prefab_files: dict = field(default_factory=dict)  # relative path -> NDJSON text
    forest: dict = field(default_factory=dict)        # forest item type -> [NDJSON lines]
    shapes: set = field(default_factory=set)          # shape paths used (prefab contents included)
    prefabs: set = field(default_factory=set)         # stock prefab paths referenced
    lots: int = 0
    warnings: list = field(default_factory=list)


def _rows(yaw):
    """BeamNG rotationMatrix rows (local axes in world) for a turn about z."""
    c, s = np.cos(yaw), np.sin(yaw)
    return np.array([[c, s, 0.0], [-s, c, 0.0], [0.0, 0.0, 1.0]])


def _r(v, k=4):
    return [round(float(x), k) for x in np.ravel(v)]


def _safe(name):
    return re.sub(r"[^A-Za-z0-9_]+", "_", name).strip("_") or "lot"


def prefab_name(template, yaw_offset=0.0):
    base = _safe(template.name)
    return base if abs(yaw_offset) < 1e-6 else f"{base}_r{int(round(yaw_offset)) % 360}"


def prefab_text(template, name):
    """NDJSON prefab of a lot template (objects relative to the lot origin)."""
    lines = [{"name": name, "class": "SimGroup", "persistentId": str(uuid.uuid4()), "__parent": "MissionGroup",
              "groupPosition": "0.000000 0.000000 0.000000"}]
    for o in template.objects:
        rot = _r(_rows(o.yaw), 6)
        if o.kind == "shape":
            lines.append({"class": "TSStatic", "persistentId": str(uuid.uuid4()), "__parent": name,
                          "position": _r(o.pos), "rotationMatrix": rot, "scale": [round(o.scale, 5)] * 3,
                          "shapeName": o.ref, "useInstanceRenderData": True})
        elif o.kind == "prefab":
            lines.append({"class": "Prefab", "persistentId": str(uuid.uuid4()), "__parent": name,
                          "filename": o.ref, "position": _r(o.pos), "rotationMatrix": rot,
                          "scale": [round(o.scale, 5)] * 3, "loadMode": "Automatic"})
    return "\n".join(json.dumps(x, separators=(",", ":")) for x in lines) + "\n"


def lot_world(lot, size):
    """(BeamNG position of the lot origin at pad height (+ its height offset), rows of its rotation)."""
    return (np.array([lot.origin[0] + size / 2.0, lot.origin[1] + size / 2.0, lot.z + getattr(lot, "z_offset", 0.0)]),
            _rows(lot.yaw))


def _prop(ent, name, default=""):
    """A Buildings-node property other lot holders (Props nodes) may not define."""
    return ent.get_property(name) if name in ent.properties else default


def resolve(lot, catalog):
    """The lot's template (Props may also name a forest item)."""
    from src.settlements.lots import resolve_lot
    return resolve_lot(lot.template, catalog, lot.yaw_offset, forest_items=lot.zone == "prop")


def building_objects(building_entities, size, group, level_name, catalog=None, heights_fn=None, expand=None,
                     driveway_materials=None):
    """BuildingExport for every lot of the Buildings nodes. expand: None = each node's Expand Prefabs."""
    from src.settlements.lots import expand as expand_lot
    from src.exporters.beamng import _decal, _line_nodes, decal_texture_length
    out = BuildingExport()
    written = {}
    for ei, ent in enumerate(building_entities):
        lots = getattr(ent, "lots", None)
        if lots is None or not len(lots):
            continue
        flat = bool(_prop(ent, "Expand Prefabs", False)) if expand is None else bool(expand)
        dirt = str(_prop(ent, "Driveway Material"))
        paved = str(_prop(ent, "Paved Driveway Material"))
        stem = getattr(ent, "EXPORT_STEM", "lot")
        missing = set()
        for k, lot in enumerate(lots.lots):
            t = resolve(lot, catalog)
            if t is None:
                missing.add(lot.template)
                continue
            pos, R = lot_world(lot, size)
            s = float(getattr(lot, "scale", 1.0))
            out.lots += 1
            name = f"{stem}_{ei}_{k}" if len(building_entities) > 1 else f"{stem}_{k}"
            for o in t.objects:
                if o.kind == "shape":
                    out.shapes.add(o.ref)
                elif o.kind == "prefab":
                    out.prefabs.add(o.ref)
            if flat:
                for prim in expand_lot(t, catalog):
                    wpos = pos + R.T @ (prim["pos"] * s)
                    wrot = prim["rotation"] @ R
                    if prim["kind"] == "shape":
                        out.shapes.add(prim["ref"])
                        out.objects.append({"class": "TSStatic", "persistentId": str(uuid.uuid4()),
                                            "__parent": group, "position": _r(wpos), "rotationMatrix": _r(wrot, 6),
                                            "scale": _r(prim["scale"] * s, 5), "shapeName": prim["ref"],
                                            "useInstanceRenderData": True})
                    else:
                        _forest(out, prim["ref"], wpos, wrot, float(prim["scale"][0]) * s)
            else:
                pname = prefab_name(t, lot.yaw_offset)
                if pname not in written:
                    written[pname] = prefab_text(t, pname)
                rel = "/".join(PREFAB_DIR + (pname + ".prefab.json",))
                out.prefab_files[rel] = written[pname]
                if any(o.kind != "forest_item" for o in t.objects):
                    obj = {"name": name, "class": "Prefab", "persistentId": str(uuid.uuid4()),
                           "__parent": group, "filename": f"/levels/{level_name}/{rel}",
                           "position": _r(pos), "rotationMatrix": _r(R, 6), "loadMode": "Automatic"}
                    if abs(s - 1.0) > 1e-6:
                        obj["scale"] = [round(s, 5)] * 3
                    out.objects.append(obj)
                else:
                    del out.prefab_files[rel]  # only forest items: nothing for a prefab to hold
                for o in t.objects:            # forest items aren't prefab members: the level's forest
                    if o.kind == "forest_item":
                        _forest(out, o.ref, pos + R.T @ (o.pos * s), _rows(o.yaw) @ R, o.scale * s)
            # Driveways: DecalRoads from inside the lot to the road edge
            if heights_fn is not None:
                for j, (pts, width, material) in enumerate(lot.driveways):
                    mat = material or (paved if lot.terrain_material.lower() in ("asphalt", "asphalt2", "concrete")
                                       else dirt)
                    if not mat or len(pts) < 2:
                        continue
                    nodes = _line_nodes(pts, heights_fn(pts), size, float(width), lift=0.03,
                                        at=_stations(pts))
                    out.objects.append(_decal(f"{name}_drive{j}", group, mat, nodes, DRIVEWAY_PRIORITY,
                                              decal_texture_length(catalog, mat, width, 5.0),
                                              drivability=-1, startEndFade=[0.3, 0.3]))
        if missing:
            out.warnings.append(f"{ent.name}: lot templates not found: " + ", ".join(sorted(missing)))
    return out


def _stations(pts):
    s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(pts, axis=0), axis=1))])
    return np.unique(np.concatenate([s, np.arange(0.0, s[-1], 3.0)]))


def _forest(out, item, pos, rows, scale):
    out.forest.setdefault(item, []).append(
        '{"ctxid":1,"pos":[%.4f,%.4f,%.4f],"rotationMatrix":[%s],"scale":%.4f,"type":%s}'
        % (pos[0], pos[1], pos[2], ",".join("%.6f" % v for v in np.ravel(rows)), scale, json.dumps(item)))


def write_prefabs(level_dir, files):
    """Write the lot prefabs (the folder is Terrano's: cleared first, so re-exporting is idempotent)."""
    import shutil
    folder = os.path.join(level_dir, *PREFAB_DIR)
    if os.path.isdir(folder):
        shutil.rmtree(folder)
    written = []
    for rel, text in files.items():
        path = os.path.join(level_dir, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        written.append(path)
    return written


def lot_paint(building_entities):
    """[(terrain material, (4, 2) world corners incl. the pad margin)] for the layer map."""
    out = []
    for ent in building_entities:
        lots = getattr(ent, "lots", None)
        for lot in (lots.lots if lots is not None else []):
            if lot.terrain_material:
                out.append((lot.terrain_material, lot.corners(lot.margin)))
    return out


def regrade_lots(heightmap, size, building_entities, road_entities, road_masks=None):
    """Grade the pads again into a heightmap at another (export) resolution, after its roads."""
    from src.core.buildings import _Planner
    hm = np.asarray(heightmap, np.float32)
    for ent in building_entities:
        lots = getattr(ent, "lots", None)
        if lots is None or not len(lots):
            continue
        graded = ent.graded_lots() if hasattr(ent, "graded_lots") else lots.lots
        if not graded:
            continue
        planner = _Planner(hm, size, ent.params(), road_entities, masks=road_masks)
        hm = planner.grade(graded)
    return hm


def lot_instance_row(pos, R, s, prim_pos, prim_rot, prim_scale):
    """(position, row-major rotation, scale) of one object of a lot placed at pos / R / scale s."""
    return (pos + R.T @ (np.asarray(prim_pos, float) * s), (np.asarray(prim_rot, float) @ R).ravel(),
            np.asarray(prim_scale, float) * s)


def preview_instances(building_entities, size, catalog=None, index=None):
    """
    {shape path: [(pos, rows, scale)]} and {forest item: [...]} of every lot, prefabs expanded.
    index: a dict filled with {(entity id, lot index): [(kind, ref, row, prim pos, prim rotation,
    prim scale)]}, so a lot's rows can be moved later (the Real view's live prop drags).
    """
    from src.settlements.lots import expand as expand_lot
    statics, forest = {}, {}
    for ent in building_entities:
        lots = getattr(ent, "lots", None)
        for li, lot in enumerate(lots.lots if lots is not None else []):
            t = resolve(lot, catalog)
            if t is None:
                continue
            pos, R = lot_world(lot, size)
            s = float(getattr(lot, "scale", 1.0))
            for prim in expand_lot(t, catalog):
                row = lot_instance_row(pos, R, s, prim["pos"], prim["rotation"], prim["scale"])
                kind = "static" if prim["kind"] == "shape" else "forest"
                group = (statics if kind == "static" else forest).setdefault(prim["ref"], [])
                if index is not None:
                    index.setdefault((getattr(ent, "id", None), li), []).append(
                        (kind, prim["ref"], len(group), np.asarray(prim["pos"], float),
                         np.asarray(prim["rotation"], float), np.asarray(prim["scale"], float)))
                group.append(row)
    return statics, forest
