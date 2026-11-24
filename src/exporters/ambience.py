"""
BeamNG export of Ambience nodes (src/core/ambience.py has the background).

Mission objects (in the export's own group): an SFXSpace per zone rectangle with its SFXAmbience datablock,
one reverb snapshot SFXEmitter and an SFXEmitter per shore point. Level files:
dynamicAudioEmitters/forestData.audioSFX.json (wind in the trees: event + a size class per forest shape)
and dynamicAudioEmitters/ribbonData.audioSFX.json (river ribbons), written in the exact line formats of
the game's audioForest.lua / audioRibbon.lua. The level's own files are kept once in
dynamicAudioEmitters.terrano_backup/ and every export starts again from them (idempotent).
"""
import json
import os
import shutil
import uuid

import numpy as np

AUDIO_DIR = "dynamicAudioEmitters"
AUDIO_BACKUP = "dynamicAudioEmitters.terrano_backup"
FOREST_FILE = "forestData.audioSFX.json"
RIBBON_FILE = "ribbonData.audioSFX.json"
ZONE_HEADROOM = 1000.0       # m added to the terrain's height range for the SFXSpace boxes (stock: 1000)
CLASS_SEL = {"Small": 1, "Medium": 2, "Large": 3}


def _f(v):
    return round(float(v), 4)


def _beam(x, z, size):
    return float(x) + size / 2.0, float(z) + size / 2.0


def ambience_objects(entities, size, group, z_range):
    """
    (mission objects, (zones, emitters)) for Ambience nodes. z_range = (min, max) terrain height of the
    exported terrain: zones span it plus ZONE_HEADROOM.
    """
    z0, z1 = float(z_range[0]), float(z_range[1])
    objects, zones, emitters = [], 0, 0
    reverb = ""
    for k, ent in enumerate(entities):
        amb = ent.ambience
        tag = f"{k + 1}_" if len(entities) > 1 else ""
        counts = {}
        for cls, x0, zz0, x1, zz1 in amb.zones:
            datablock = ent.zone_ambience(cls)
            if not datablock:
                continue
            bx0, by0 = _beam(x0, zz0, size)
            bx1, by1 = _beam(x1, zz1, size)
            counts[cls] = counts.get(cls, 0) + 1
            objects.append({
                "name": f"amb_{tag}{cls.lower().replace(' ', '_')}_{counts[cls]}", "class": "SFXSpace",
                "persistentId": str(uuid.uuid4()), "__parent": group,
                "position": [_f((bx0 + bx1) / 2), _f((by0 + by1) / 2), _f((z0 + z1) / 2)],
                "scale": [_f(bx1 - bx0), _f(by1 - by0), _f(z1 - z0 + ZONE_HEADROOM)],
                "soundAmbience": datablock})
            zones += 1
        event = str(ent.get_property("Shore Event") or "").strip()
        if event and len(amb.shores):
            ref = float(ent.get_property("Shore Reference Distance"))
            far = float(ent.get_property("Shore Max Distance"))
            for i, (x, level, z) in enumerate(amb.shores):
                bx, by = _beam(x, z, size)
                objects.append({
                    "name": f"amb_{tag}shore_{i + 1}", "class": "SFXEmitter", "persistentId": str(uuid.uuid4()),
                    "__parent": group, "position": [_f(bx), _f(by), _f(level + 0.5)], "fadeInTime": 0,
                    "fadeOutTime": 0, "isLooping": False, "referenceDistance": _f(ref), "maxDistance": _f(far),
                    "scale": [_f(far)] * 3, "track": event, "useTrackDescriptionOnly": True})
                emitters += 1
        reverb = reverb or ent.reverb_track()
    if reverb:
        # As stock levels: a non-3D emitter whose snapshot sets the level's reverb
        objects.append({
            "name": "amb_reverb", "class": "SFXEmitter", "persistentId": str(uuid.uuid4()), "__parent": group,
            "position": [_f(size / 2), _f(size / 2), _f(z1 + 50.0)], "fadeInTime": 0, "fadeOutTime": 0,
            "is3D": False, "isLooping": False, "maxDistance": 0.01, "referenceDistance": 0,
            "scale": [0.01, 0.01, 0.01], "track": reverb, "useTrackDescriptionOnly": True})
        emitters += 1
    return objects, (zones, emitters)


# --- Forest wind ------------------------------------------------------------------------------------------

def foliage_type_classes(foliage_entities, tier_classes):
    """{forest item type: audio class name} for the Foliage nodes' tiers (the largest class wins)."""
    rank = {"Off": 0, "Small": 1, "Medium": 2, "Large": 3}
    out = {}
    for ent in foliage_entities:
        params = ent.tier_params()
        for name, tp in params.items():
            cls = tier_classes.get(name, "Off")
            names = list(tp.types()) + list(tp.boulder_type_list())
            for on in (tp.material_types or {}).values():
                names += list(on)
            for t in names:
                if t not in out or rank[cls] > rank[out[t]]:
                    out[t] = cls
    return out


def _level_item_shapes(level_dir):
    path = os.path.join(level_dir, "art", "forest", "managedItemData.json")
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return {k: (v.get("shapeFile") or v.get("shapeName") or "") for k, v in data.items() if isinstance(v, dict)}


def item_shape(name, catalog=None, level_shapes=None):
    """A forest item's shapeFile exactly as its datablock writes it (the game matches that string)."""
    if level_shapes and level_shapes.get(name):
        return level_shapes[name]
    if catalog is not None:
        a = catalog.find("forest_item", name)
        if a is not None:
            try:
                d = catalog.definition(a) or {}
            except Exception:
                d = {}
            shape = d.get("shapeFile") or d.get("shapeName") or a.meta.get("shape") or ""
            if shape:
                return shape if shape.startswith("/") or "/" not in shape else "/" + shape.lstrip("/")
    return None


def forest_audio_lines(entity, type_classes, catalog=None, level_dir=None, excluded=()):
    """(NDJSON lines of forestData.audioSFX.json, [types without a known shape]). `excluded` types
    (roadside items, lamps) are listed with include 0, since the game includes unlisted shapes."""
    main, room = entity.wind_events()
    meta = ('{"type":"meta","version":1,"mainEvent":%s,"nodeVisDrawRadius":1000,"nodeVisSphereRadius":1.5,'
            '"showNodes":0,"selectedRow":0,"roomtoneEnabled":%d,"roomtoneEvent":%s,"roomtoneZ":0}'
            % (json.dumps(main), 1 if room else 0, json.dumps(room)))
    level_shapes = _level_item_shapes(level_dir) if level_dir else {}
    rows, missing = {}, []
    items = dict(type_classes)
    for t in excluded:
        items.setdefault(t, "Off")
    for t, cls in sorted(items.items()):
        shape = item_shape(t, catalog, level_shapes)
        if not shape:
            missing.append(t)
            continue
        sel = CLASS_SEL.get(cls, 0)
        cur = rows.get(shape)
        if cur is None or sel > cur:
            rows[shape] = sel
    lines = [meta]
    for shape, sel in sorted(rows.items()):
        lines.append('{"type":"shape","shape":%s,"include":%d,"classSel":%d,"classOvr":%d}'
                     % (json.dumps(shape), 1 if sel else 0, max(sel, 1), 1 if sel else 0))
    return lines, missing


# --- Rivers ---------------------------------------------------------------------------------------------

def ribbon_lines(entities, size):
    """NDJSON lines of ribbonData.audioSFX.json: one per ribbon, nodes as left/right pairs."""
    lines = []
    for ent in entities:
        river = str(ent.get_property("River Event") or "").strip()
        front = str(ent.get_property("River Front Event") or "").strip() or river
        fall = str(ent.get_property("Waterfall Event") or "").strip() or river
        if not river:
            continue
        for rb in ent.ambience.ribbons:
            ev = fall if rb.waterfall else river
            nodes = []
            for i in range(len(rb.left)):
                for p in (rb.left[i], rb.right[i]):
                    bx, by = _beam(p[0], p[1], size)
                    nodes.append('{"x":%.10g,"y":%.10g,"z":%.10g,"depth":%.10g}'
                                 % (bx, by, float(rb.z[i]), max(float(rb.depth[i]), 0.1)))
            lines.append(
                '{"persistantId":"%s","name":%s,"isEnabled":1,"isAmbient":0,"isUpRibbon":1,"isTopActive":1,'
                '"isQuadAndVolume":0,"speed":%.10g,"eventNameA":%s,"eventNameF":%s,"eventNameB":%s,'
                '"eventNameR":%s,"eventNameL":%s,"nodes":[%s]}'
                % (uuid.uuid4(), json.dumps(rb.name), rb.speed, json.dumps(front), json.dumps(ev), json.dumps(ev),
                   json.dumps(ev), json.dumps(ev), ",".join(nodes)))
    return lines


# --- Files ----------------------------------------------------------------------------------------------

def write_audio_files(level_dir, forest=None, ribbons=None):
    """
    Rebuild <level>/dynamicAudioEmitters from the level's originals (backed up once) with our files:
    forest / ribbons are line lists replacing that file, or None to keep the original. Returns written paths.
    """
    out_dir = os.path.join(level_dir, AUDIO_DIR)
    backup = os.path.join(level_dir, AUDIO_BACKUP)
    if not os.path.isdir(backup):
        if os.path.isdir(out_dir):
            shutil.copytree(out_dir, backup)
        else:
            os.makedirs(backup)
    os.makedirs(out_dir, exist_ok=True)
    written = []
    for name, lines in ((FOREST_FILE, forest), (RIBBON_FILE, ribbons)):
        path = os.path.join(out_dir, name)
        if lines is not None:
            with open(path, "w", encoding="utf-8", newline="\n") as f:
                f.write("\n".join(lines) + ("\n" if lines else ""))
            written.append(path)
        else:
            orig = os.path.join(backup, name)
            if os.path.exists(orig):
                shutil.copyfile(orig, path)
                written.append(path)
            elif os.path.exists(path):
                os.remove(path)
    return written


def level_audio_objects(level_dir, own_group_dir):
    """Number of SFXSpace / SFXEmitter objects the level has outside our group."""
    from src.exporters.beamng import _read_ndjson
    main = os.path.join(level_dir, "main")
    n = 0
    for root, _dirs, files in os.walk(main):
        if os.path.normpath(root) == os.path.normpath(own_group_dir) or "items.level.json" not in files:
            continue
        n += sum(1 for o in _read_ndjson(os.path.join(root, "items.level.json"))
                 if o.get("class") in ("SFXSpace", "SFXEmitter"))
    return n


def export_ambience(level_dir, group_dir, entities, foliage_entities, size, group, z_range, options,
                    extra_forest_types=()):
    """Everything for an export: returns (mission objects, written files, summary dict). Warnings go to
    options.warnings."""
    objects, (zones, emitters) = ambience_objects(entities, size, group, z_range)
    forest = None
    wind = next((e for e in entities if e.get_property("Forest Wind Enabled") and e.wind_events()[0]), None)
    if wind is not None and foliage_entities:
        classes = foliage_type_classes(foliage_entities, wind.tier_classes())
        forest, missing = forest_audio_lines(wind, classes, options.catalog, level_dir, excluded=extra_forest_types)
        if missing:
            options.warnings.append("Forest wind: no shape found for forest items " + ", ".join(sorted(missing)))
    lines = ribbon_lines([e for e in entities if e.get_property("Rivers Enabled")], size)
    ribbons = lines if lines else None
    written = write_audio_files(level_dir, forest, ribbons)
    own = level_audio_objects(level_dir, group_dir)
    if own:
        options.warnings.append(f"The level has {own} sound objects of its own (SFXSpace / SFXEmitter) placed for "
                                "its old terrain; they still play. Delete them in the World Editor if they "
                                "don't fit.")
    n_ribbons = len(lines)
    return objects, written, {"zones": zones, "emitters": emitters, "ribbons": n_ribbons,
                              "forest_shapes": max(0, len(forest) - 1) if forest else 0}
