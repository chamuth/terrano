"""Top-down preview image of a processed scene (example READMEs, BeamNG level previews)."""
import numpy as np
from PIL import Image, ImageDraw

from src.core.roads import CLASS_COLORS
from src.core.scene import EntityType


def enabled_entities(root, etype):
    """Enabled entities of a type in processing (pre-order) order."""
    out = []

    def walk(e):
        if not e.get_property("Enabled"):
            return
        if e.entity_type == etype:
            out.append(e)
        for c in e.get_children():
            walk(c)
    walk(root)
    return out


def render_preview(root, hm, size, path=None, px=900):
    """
    Top-down map of a processed scene: hillshade coloured by the last Ground Cover node (or a height
    ramp), water, canopy, rivers, roads by class (bridges in cyan) and guardrails. Returns a PIL image
    and saves it when `path` is given.
    """
    hm = np.asarray(hm, dtype=np.float32)
    n = hm.shape[0]
    cell = size / (n - 1)
    gz, gx = np.gradient(hm.astype(np.float64), cell)
    # Hillshade (light from the north-west)
    nx, ny, nz = -gx, -gz, np.ones_like(gx)
    norm = np.sqrt(nx * nx + ny * ny + nz * nz)
    light = np.array([-0.5, -0.6, 0.62])
    light /= np.linalg.norm(light)
    shade = np.clip((nx * light[0] + ny * light[1] + nz * light[2]) / norm, 0, 1)

    t = (hm - hm.min()) / max(float(np.ptp(hm)), 1e-6)
    stops = np.array([[0.36, 0.55, 0.3], [0.55, 0.62, 0.38], [0.6, 0.5, 0.36], [0.85, 0.85, 0.85]])
    pos = np.array([0.0, 0.4, 0.75, 1.0])
    base = np.stack([np.interp(t, pos, stops[:, k]) for k in range(3)], axis=-1)
    # Ground Cover nodes in order, each over what it paints (as the export's layer map does)
    from src.core.ground_cover import UNPAINTED
    for g in enabled_entities(root, EntityType.GROUND_COVER):
        if g.index_map is None:
            continue
        col = g.preview(max_resolution=n).astype(np.float64)
        idx = g.index_map
        if idx.shape[0] != col.shape[0]:
            k = np.rint(np.linspace(0, idx.shape[0] - 1, col.shape[0])).astype(int)
            idx = idx[np.ix_(k, k)]
        if col.shape[0] != n:
            col = np.asarray(Image.fromarray((col * 255).astype(np.uint8)).resize((n, n)), np.float64) / 255
            k = np.rint(np.linspace(0, idx.shape[0] - 1, n)).astype(int)
            idx = idx[np.ix_(k, k)]
        painted = idx != UNPAINTED
        base[painted] = col[painted]
    rgb = base * (0.35 + 0.75 * shade[..., None])

    waters = enabled_entities(root, EntityType.WATER)
    if waters:
        from src.core.water import merge_water
        _lv, wet = merge_water(waters, n)
        if wet is not None:
            rgb[wet] = rgb[wet] * 0.25 + np.array([0.15, 0.4, 0.75]) * 0.75

    fols = enabled_entities(root, EntityType.FOLIAGE)
    for f in fols:
        for name, tier in f.foliage.tiers.items():
            if len(tier) == 0:
                continue
            if name in ("Canopy", "Small Trees"):
                xz, col, k = tier.xz, np.array([0.08, 0.25, 0.1]), 0.55
            elif name == "Rocks":           # boulders only: light grey specks
                xz, col, k = tier.xz[tier.group == 1], np.array([0.78, 0.77, 0.74]), 0.7
            else:
                continue
            cr = np.clip(np.rint((xz + size / 2) / size * (n - 1)).astype(int), 0, n - 1)
            rgb[cr[:, 1], cr[:, 0]] = rgb[cr[:, 1], cr[:, 0]] * (1.0 - k) + col * k

    img = Image.fromarray(np.clip(rgb * 255, 0, 255).astype(np.uint8)).resize((px, px), Image.BICUBIC)
    draw = ImageDraw.Draw(img)
    to_px = lambda xz: [((x + size / 2) / size * (px - 1), (z + size / 2) / size * (px - 1)) for x, z in xz]  # noqa
    for ent in enabled_entities(root, EntityType.WATER):
        for river in ent.water.rivers:
            w = max(1, int(round(float(np.median(river.width)) / size * px)) + 1)
            draw.line(to_px(river.points), fill=(45, 105, 200), width=w)
    # Farm fields and building lots (pads), under the roads
    for ent in enabled_entities(root, EntityType.SETTLEMENT):
        for s in getattr(ent, "settlements", []):
            for f in s.fields:
                draw.polygon(to_px(f), outline=(150, 175, 70))
    for ent in enabled_entities(root, EntityType.BUILDINGS) + enabled_entities(root, EntityType.PROPS):
        for lot in ent.lots.lots:
            fill = (235, 150, 60) if lot.zone in ("fuel", "service") else                 (95, 210, 190) if lot.zone == "prop" else (225, 215, 195)
            draw.polygon(to_px(lot.corners()), fill=fill, outline=(70, 60, 50))
    for ent in enabled_entities(root, EntityType.ROAD):
        from src.core.roads import class_rank
        for road in sorted(ent.network.roads, key=lambda r: -class_rank(r.cls)):
            col = tuple(int(c * 255) for c in CLASS_COLORS.get(road.cls, (0.8, 0.8, 0.8))[:3])
            width = {"A+": 6, "A": 4, "B": 3, "C": 2}.get(road.cls, 2)
            if road.kind == "ramp":
                width = 3
            step = max(1, len(road.points) // 400)
            draw.line(to_px(road.points[::step]), fill=(30, 30, 30), width=width + 2)
            draw.line(to_px(road.points[::step]), fill=col, width=width)
            for a, b in road.bridges:
                draw.line(to_px(road.points[a:b + 1]), fill=(60, 230, 255), width=width + 1)
    for ent in enabled_entities(root, EntityType.ROADSIDE):
        rails = ent.roadside.categories.get("Guardrails")
        if rails is not None and len(rails):
            for x, y in to_px(rails.xz[::2]):
                draw.point((x, y), fill=(235, 235, 245))
    if path:
        img.save(path)
    return img
