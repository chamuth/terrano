"""
Project trees: definitions saved in the project and built into BeamNG assets.

    <project>/assets/trees/<name>.tree.json          the definition (species, parameters, variants, seed)
    <project>/assets/shapes/terrano_trees/<name>/    built output: <name>_v<i>.dae + main.materials.json
    <project>/assets/forest/managedItemData.json     forest items <name>_v0 .. <name>_v<n-1>

Trees are generator graphs (graph.py, format 2); format-1 files (species + parameters) are migrated when
loaded. Building again overwrites the output under the same names, so Foliage nodes (and levels exported
before) pick up the new trees on the next export. Foliage `Item Types` may name a tree: `expand_types`
turns it into its variants' forest items (the registry is filled by `register_project`).

Material names carry the tree's random `uid`, because BeamNG loads the materials of every installed
mod level into one namespace (first definition wins): two projects' "oak" trees must not collide.
"""
import glob
import json
import os
import re
import shutil
import uuid

from src.assets.project_assets import safe_name, project_vpath, _read_json, _write_json
from src.trees import graph, materials as tree_materials
from src.trees.generator import GENERATOR_VERSION, build_model
from src.trees.species import SPECIES
from src.trees.templates import migrate, new_document

TREES_DIR = "trees"
SHAPES_DIR = ("shapes", "terrano_trees")
MAX_VARIANTS = 12


def tree_path(project_dir, name):
    return os.path.join(project_dir, "assets", TREES_DIR, safe_name(name) + ".tree.json")


def new_tree(name, species="oak", variants=4, seed=None, params=None):
    """A new tree from a species template (`params`: format-1 parameters to start from)."""
    species = species if species in SPECIES else "oak"
    t = {"name": safe_name(name), "species": species, "uid": uuid.uuid4().hex[:6], "variants": int(variants),
         "seed": int(seed if seed is not None else uuid.uuid4().int % 100000), "generator": GENERATOR_VERSION}
    t.update(new_document(species, params))
    return t


def item_names(tree):
    return [f"{tree['name']}_v{i}" for i in range(max(1, min(MAX_VARIANTS, int(tree.get("variants", 1)))))]


def material_names(tree):
    base = f"trn_{tree['name']}_{tree.get('uid', 'x')}"
    slots = tree.get("materials") or {"bark": 1, "leaves": 1, "leaves_distant": 1}
    return {slot: f"{base}_{safe_name(slot)}" for slot in slots}


def variant_seed(tree, i):
    return int(tree.get("seed", 0)) * 1009 + i * 7919 + 17


def list_trees(project_dir):
    out = []
    if not project_dir:
        return out
    for path in sorted(glob.glob(os.path.join(project_dir, "assets", TREES_DIR, "*.tree.json"))):
        try:
            with open(path, encoding="utf-8") as f:
                t = json.load(f)
            if isinstance(t, dict) and t.get("name"):
                out.append(migrate(t))
        except (OSError, ValueError):
            continue
    return out


def load_tree(project_dir, name):
    path = tree_path(project_dir, name)
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        return migrate(json.load(f))


def save_tree(project_dir, tree):
    if not project_dir:
        raise ValueError("Save the project first: trees live in the project folder.")
    path = tree_path(project_dir, tree["name"])
    os.makedirs(os.path.dirname(path), exist_ok=True)
    _write_json(path, tree)
    return path


def _materials(tree):
    return tree_materials.material_defs(tree, material_names(tree))


def forest_item(tree, item, model, shape_vpath):
    sp = SPECIES.get(tree.get("species")) or SPECIES["oak"]
    d = {"name": item, "internalName": item, "class": "TSForestItemData",
         "persistentId": str(uuid.uuid5(uuid.NAMESPACE_URL, f"terrano-tree/{tree.get('uid')}/{item}")),
         "shapeFile": shape_vpath, "radius": round(max(0.3, model.trunk_radius * 1.5), 3),
         "annotation": "NATURE"}
    d.update(sp.wind)
    for k in ("windScale", "trunkBendScale", "branchAmp", "detailAmp", "detailFreq"):
        if k in tree.get("wind", {}):
            d[k] = float(tree["wind"][k])
    return d


def build_tree(project_dir, tree, progress=None):
    """Generate every variant and write shapes, materials and forest items. Returns the item names."""
    tree.update(migrate(tree))
    problems = graph.validate(tree)
    if problems:
        raise ValueError(" ".join(problems))
    save_tree(project_dir, tree)
    out_dir = os.path.join(project_dir, "assets", *SHAPES_DIR, tree["name"])
    if os.path.isdir(out_dir):
        shutil.rmtree(out_dir)
    os.makedirs(out_dir)
    from src.trees.dae import dae_bytes
    mats = material_names(tree)
    _write_json(os.path.join(out_dir, "main.materials.json"), _materials(tree))
    items = item_names(tree)
    defs = {}
    for i, item in enumerate(items):
        if progress:
            progress(i / len(items), f"Building {item}")
        model = build_model(tree, variant_seed(tree, i))
        with open(os.path.join(out_dir, item + ".dae"), "wb") as f:
            f.write(dae_bytes(model, item, mats))
        vpath = project_vpath(*SHAPES_DIR, tree["name"], item + ".dae")
        defs[item] = forest_item(tree, item, model, vpath)
    # Forest items: replace this tree's old variants (any count), keep everything else
    path = os.path.join(project_dir, "assets", "forest", "managedItemData.json")
    data = _read_json(path)
    data = {k: v for k, v in data.items() if not _is_variant(k, tree["name"])}
    data.update(defs)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    _write_json(path, data)
    tree["built"] = {"generator": GENERATOR_VERSION, "items": items}
    save_tree(project_dir, tree)
    _registry[tree["name"]] = items
    if progress:
        progress(1.0, "Done")
    return items


def _is_variant(item, name):
    return re.fullmatch(re.escape(name) + r"_v\d+", item) is not None


def delete_tree(project_dir, name):
    name = safe_name(name)
    p = tree_path(project_dir, name)
    if os.path.exists(p):
        os.remove(p)
    out_dir = os.path.join(project_dir, "assets", *SHAPES_DIR, name)
    if os.path.isdir(out_dir):
        shutil.rmtree(out_dir)
    path = os.path.join(project_dir, "assets", "forest", "managedItemData.json")
    if os.path.exists(path):
        data = _read_json(path)
        _write_json(path, {k: v for k, v in data.items() if not _is_variant(k, name)})
    _registry.pop(name, None)


def needs_rebuild(tree):
    """True when the tree was never built, or its settings changed since (the caller compares)."""
    return not tree.get("built")


# ---------------------------------------------------------------------------------------------
# Tree names in Foliage item types
# ---------------------------------------------------------------------------------------------
_registry = {}          # tree name -> built forest item names


def register_project(project_dir):
    """Make the project's built trees usable by name in item type lists."""
    _registry.clear()
    for t in list_trees(project_dir):
        built = t.get("built") or {}
        if built.get("items"):
            _registry[t["name"]] = list(built["items"])


def registered():
    return dict(_registry)


def expand_types(types):
    """('my_oak', 'tree_aspen_a') -> ('my_oak_v0', 'my_oak_v1', ..., 'tree_aspen_a')."""
    out = []
    for t in types:
        out.extend(_registry.get(t, [t]))
    return tuple(out)


def describe(tree):
    tree = migrate(tree)
    sp = SPECIES.get(tree.get("species")) or SPECIES["oak"]
    trunk = next((g for g in graph.ordered(tree) if g["type"] in ("Branch", "Frond")), None)
    h = graph.resolve(trunk)["Length"].v if trunk else 0.0
    n = len([g for g in tree["generators"] if g["type"] != "Tree"])
    return f"{sp.label} template, {h:.0f} m trunk, {n} generators, {len(item_names(tree))} variants"
