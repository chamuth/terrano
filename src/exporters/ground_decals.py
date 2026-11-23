"""
Terrain decals: DecalData instances scattered over a Ground Cover layer's painted area (export-only).

Ghost Recon Wildlands breaks up its terrain materials with decals placed by the same rules that paint
them (material, flow, curvature). Here each Ground Cover layer can name DecalData (`Decals`, e.g. fallen
leaves on the forest floor, dirty ground on mud, gravel on rocky dirt) with a rate per hectare and a
size: they go on pixels painted with that layer, away from its edges (so they don't spill onto the
neighbouring material), off the road surfaces and out of Keep Out masks. The result is a
`road_details.RoadDetails` with decal instances only, so `decal_rows` / `write_decals` and the Real
preview handle it like the road detail.
"""
import numpy as np
from scipy import ndimage

from src.exporters.road_details import DetailDecal, RoadDetails

MAX_GROUND_DECALS = 40000      # per Ground Cover node (BeamNG draws every instance in view)
PLAN_RESOLUTION = 1024         # the index map is planned at most at this resolution
ROAD_MARGIN = 1.0              # m between a decal's edge and a road surface


def plan_ground_decals(entity, size, rects=None, seed=0, road_distance=None):
    """
    (RoadDetails, warnings) for a GroundCoverEntity's painted `index_map` (world x/z, deterministic per
    seed). road_distance: metres from the nearest road surface at index-map resolution (None = no roads).
    rects(decal name) -> texture rectangle count of a DecalData (1 without the asset library).
    """
    out, warnings = RoadDetails(), []
    index = getattr(entity, "index_map", None)
    if index is None:
        return out, warnings
    rects = rects or (lambda name: 1)
    n = index.shape[0]
    step = max(1, int(np.ceil(n / PLAN_RESOLUTION)))
    idx = index[::step, ::step]
    m = idx.shape[0]
    cell = float(size) / (n - 1) * step
    roads = None
    if road_distance is not None:
        roads = np.asarray(road_distance, np.float32)[::step, ::step][:m, :m]
    keep_out = None
    if hasattr(entity, "preceding"):
        from src.core.foliage import keep_out_field
        keep_out, _sig = keep_out_field(entity, m)
    per_layer = []
    for i, layer in enumerate(entity.layer_params()):
        if not layer.enabled or not layer.decals or layer.decal_rate <= 0 or layer.decal_size <= 0:
            continue
        on = idx == i
        if not on.any():
            continue
        # Pixels at least ~a third of a decal inside the layer (and clear of roads)
        inside = ndimage.distance_transform_edt(on) * cell
        ok = inside >= max(0.35 * layer.decal_size, 0.5 * cell)
        if roads is not None:
            ok &= roads >= layer.decal_size * 0.7 + ROAD_MARGIN
        if keep_out is not None:
            ok &= keep_out < 0.5
        cells = np.flatnonzero(ok)
        if len(cells) == 0:
            continue
        rng = np.random.default_rng([int(seed) & 0xFFFFFFFF, int(layer.seed_offset), 9])   # stable layer id
        area_ha = len(cells) * cell * cell / 10000.0
        count = int(rng.poisson(layer.decal_rate * area_ha))
        per_layer.append((i, layer, cells, count, rng))
    total = sum(c for *_x, c, _r in per_layer)
    keep = min(1.0, MAX_GROUND_DECALS / total) if total else 1.0
    if keep < 1.0:
        warnings.append(f"{entity.name}: ground decals capped at {MAX_GROUND_DECALS:,} "
                        f"({total:,} requested); lower the layers' Decals /ha.")
    for i, layer, cells, count, rng in per_layer:
        count = int(round(count * keep))
        if count <= 0:
            continue
        pick = rng.choice(cells, count)
        r, c = np.divmod(pick, m)
        jitter = rng.random((count, 2))
        x = (c + jitter[:, 0] - 0.5) * cell - size / 2.0
        z = (r + jitter[:, 1] - 0.5) * cell - size / 2.0
        xz = np.clip(np.column_stack([x, z]), -size / 2.0, size / 2.0)
        sizes = layer.decal_size * rng.uniform(0.75, 1.3, count)
        # Don't stack them: thin to ~half a decal apart
        from src.core.foliage import _thin
        sel = _thin(xz, float(layer.decal_size) * 0.5, np.random.RandomState(int(rng.integers(2 ** 31 - 1))))
        names = list(layer.decals)
        which = rng.integers(len(names), size=count)
        yaw = rng.uniform(0.0, 2.0 * np.pi, count)
        rect_n = {name: max(int(rects(name)), 1) for name in names}
        rect = [int(rng.integers(rect_n[names[w]])) for w in which]
        for k in np.flatnonzero(sel):
            out.decals.append(DetailDecal("ground", names[which[k]], xz[k], 0.0, float(yaw[k]),
                                          round(float(sizes[k]), 2), rect[k], -1))
    return out, warnings


def ground_decal_rows(ground_entities, road_entities, size, heights_fn, rects=None, seed_base=0):
    """({DecalData name: [main.decals.json rows]}, instance count, warnings) for every Ground Cover node."""
    from src.core.ground_cover import road_distance_field
    from src.exporters.road_details import decal_rows
    rows, count, warnings = {}, 0, []
    for k, ent in enumerate(ground_entities):
        if getattr(ent, "index_map", None) is None or not hasattr(ent, "layer_params"):
            continue
        n = ent.index_map.shape[0]
        roads = road_distance_field(road_entities, n, size)          # every exported road surface
        seed = int(ent.get_property("Seed")) * 131 + k + seed_base
        plan, warn = plan_ground_decals(ent, size, rects, seed, roads)
        warnings += warn
        for name, r in decal_rows(plan, size, heights_fn, seed).items():
            rows.setdefault(name, []).extend(r)
        count += len(plan.decals)
    return rows, count, warnings
