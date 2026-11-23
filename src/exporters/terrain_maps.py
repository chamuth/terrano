"""
Terrain-wide base maps for new BeamNG levels.

BeamNG's terrain shader takes the colour from each material's base map (detail maps are neutral grey
overlays), tiled every `*BaseTexSize` terrain squares (not metres). Stock levels (small_island, johnson_valley) point every
material at the same whole-terrain maps (`t_terrain_base_b.png` etc., 2048 or 4096 px, BaseTexSize =
.ter size), so the colour varies across the terrain instead of one flat colour per material.

`terrain_base_maps` builds those maps from the exported layer map like a large open-world terrain is
painted: each material's colour is graded into a natural range (olive greens, dull soils), then varied
by a vigour field (lush tints in damp hollows, shaded and low ground; dry straw tints on ridges, sun-
facing and high ground; noise at 700/180/45 m), mottled at 12/30 m, with bare soil showing through on
steep vegetated ground and materials fading into each other over several metres. No hillshade: the
engine lights the terrain.

Orientation (measured on small_island and johnson_valley: the layer map explains half the base map's
variance one way round, ~1% any other): image row 0 is the terrain's last .ter row (largest y), i.e.
the image is the .ter grid flipped vertically.
"""
import numpy as np
from PIL import Image
from scipy import ndimage

BASE_MAP_MAX_PX = 2048       # stock levels use 2048 (small maps) or 4096; 2048 keeps ~1-2 m per pixel
BASE_MAP_MIN_PX = 512

# Natural grading of the material colours (stock base maps: olive greens, hue ~60-80 deg, saturation
# mostly under 0.5; italy, east_coast_usa and jungle_rock_island measured). Saturated "game greens"
# and bright orange soils read cartoonish under BeamNG's sun.
GREEN_HUE = 72.0             # degrees: olive
GREEN_HUE_KEEP = 0.45        # fraction of a green's offset from GREEN_HUE that is kept
MAX_SATURATION = 0.50
VEG_MAX_VALUE = 0.42         # vegetation is dark (albedo); brighter greens look like plastic
EARTH_MAX_SATURATION = 0.40

# Albedo variation, the way large open-world terrains are painted (Ghost Recon Wildlands' material
# sets: vigour from moisture, landform and sun exposure, bare soil on steep ground, mottling at several
# scales). `vigour` > 0 shifts towards each material's lush tint (darker, greener), < 0 towards its
# dry tint (straw, lighter); non-vegetation only gets lighter/darker and warmer/cooler.
VIGOUR_NOISE = 0.55          # weight of the multi-scale noise (wavelengths below)
VIGOUR_SCALES = ((700.0, 0.50), (180.0, 0.35), (45.0, 0.15))
VIGOUR_DAMP = 0.65           # wet hollows and drainage lines: lush
VIGOUR_RIDGE = 0.45          # convex ground: dry
VIGOUR_SUN = 0.35            # sun-facing slopes: dry, shaded ones lush
VIGOUR_ALTITUDE = 0.30       # higher ground: drier, lower: lusher
MOTTLE = 0.07                # fine brightness mottling (12 m and 30 m)
BARE_SLOPE = (22.0, 42.0)    # degrees: vegetation thins to bare soil between these
BARE_MAX = 0.45              # at most this much soil colour on the steepest ground
BARE_SOIL = (104, 96, 80)
BLEND_WIDE = 0.35            # share of the material colour blurred over ~6 m (wide, soft transitions)


def _hsv(rgb):
    import colorsys
    return colorsys.rgb_to_hsv(*(float(c) / 255.0 for c in rgb))


def _rgb(h, s, v):
    import colorsys
    return tuple(255.0 * c for c in colorsys.hsv_to_rgb(h % 1.0, min(max(s, 0.0), 1.0), min(max(v, 0.0), 1.0)))


def vegetation_amount(rgb):
    """0..1: how much a colour reads as vegetation (green-yellow hue with some saturation)."""
    h, s, _v = _hsv(rgb)
    deg = h * 360.0
    hue = float(np.clip((deg - 48.0) / 14.0, 0, 1) * np.clip((175.0 - deg) / 25.0, 0, 1))
    return hue * float(np.clip((s - 0.12) / 0.12, 0, 1))


def natural_color(rgb):
    """A material colour graded into the range of natural ground (see GREEN_HUE etc.)."""
    h, s, v = _hsv(rgb)
    veg = vegetation_amount(rgb)
    if veg > 0:
        deg = h * 360.0
        deg = deg + veg * (1.0 - GREEN_HUE_KEEP) * (GREEN_HUE - deg)
        s = min(s, MAX_SATURATION + (1 - veg) * 0.2)
        v = min(v, VEG_MAX_VALUE + (1 - veg) * 0.2)
        return _rgb(deg / 360.0, s, v)
    return _rgb(h, min(s, EARTH_MAX_SATURATION), v)


def tints(rgb):
    """(lush, dry) variants of a (graded) material colour, 0..255."""
    h, s, v = _hsv(rgb)
    veg = vegetation_amount(rgb)
    deg = h * 360.0
    # vegetation: lush = deeper, slightly bluer green; dry = straw, lighter, less saturated
    lush_v = _rgb((deg + 8.0 * veg) / 360.0, s * (1 + 0.12 * veg), v * (0.80 - 0.04 * veg))
    dry_v = _rgb((deg - 26.0 * veg) / 360.0, s * (1 - 0.18 * veg), min(v * (1.12 + 0.22 * veg), 0.62))
    return np.asarray(lush_v), np.asarray(dry_v)


def base_map_px(n):
    """Base map size for an n x n export grid: a power of two, at most BASE_MAP_MAX_PX."""
    p = 2 ** int(np.ceil(np.log2(max(int(n), 1))))
    return int(min(max(p, BASE_MAP_MIN_PX), BASE_MAP_MAX_PX))


def _resample(img_mode_l_or_rgb, px):
    """Area average when shrinking (keeps the dithered material blends), bilinear when growing."""
    w = img_mode_l_or_rgb.size[0]
    return img_mode_l_or_rgb.resize((px, px), Image.Resampling.BOX if w >= px else Image.Resampling.BILINEAR)


def _noise(px, size, scale, seed, octaves=3):
    """fBm normalised to about [-1, 1]; scales finer than two pixels are skipped (zeros)."""
    from src.core.foliage import fbm_noise
    cell = float(size) / max(px - 1, 1)
    if scale < 2.0 * cell:
        return np.zeros((px, px), np.float32)
    return (np.clip(fbm_noise(px, float(size), scale, seed, octaves=octaves), -2.5, 2.5) / 2.5).astype(np.float32)


def _fields(heightmap, terrain_size, px, seed, sun_azimuth=200.0):
    """(vigour in [-1, 1], brightness factor, bare-soil amount 0..1), px x px, in .ter row order."""
    size = float(terrain_size)
    vig = np.zeros((px, px), np.float32)
    for k, (scale, wgt) in enumerate(VIGOUR_SCALES):
        vig += VIGOUR_NOISE * wgt * _noise(px, size, scale, seed + 11 * k)
    bright = 1.0 + MOTTLE * (0.6 * _noise(px, size, 12.0, seed + 5, 2) + 0.4 * _noise(px, size, 30.0, seed + 6, 2))
    bare = np.zeros((px, px), np.float32)
    if heightmap is not None:
        from src.core.foliage import moisture_field, sun_facing
        hm = np.asarray(heightmap, np.float32)
        h = np.asarray(Image.fromarray(hm, "F").resize((px, px), Image.Resampling.BILINEAR), np.float32)
        cell = size / max(px - 1, 1)
        # Convexity at ~25 m: ridges positive, hollows negative (normalised)
        sigma = max(25.0 / cell, 1.0)
        lap = ndimage.gaussian_laplace(h.astype(np.float64), sigma) / (cell * cell)
        scale = np.percentile(np.abs(lap), 95)
        convex = np.clip(-lap / scale, -1.0, 1.0) if scale > 0 else np.zeros_like(lap)
        wet = moisture_field(hm)
        wet = np.asarray(Image.fromarray(wet, "F").resize((px, px), Image.Resampling.BILINEAR), np.float32)
        damp = np.clip(np.maximum(wet, -convex), 0.0, 1.0)
        facing = sun_facing(h, size, sun_azimuth, smooth=8.0)
        lo, hi = float(h.min()), float(h.max())
        alt = (h - lo) / max(hi - lo, 1e-6) - 0.5
        vig += (VIGOUR_DAMP * damp - VIGOUR_RIDGE * np.clip(convex, 0.0, 1.0) - VIGOUR_SUN * facing
                - VIGOUR_ALTITUDE * alt).astype(np.float32)
        hs = ndimage.gaussian_filter(h, max(3.0 / cell, 0.5))
        gz, gx = np.gradient(hs, cell)
        slope = np.degrees(np.arctan(np.hypot(gx, gz)))
        t = np.clip((slope - BARE_SLOPE[0]) / (BARE_SLOPE[1] - BARE_SLOPE[0]), 0.0, 1.0)
        # broken up by noise so steep ground shows patches of soil, not a contour band
        brk = 0.5 + 0.5 * _noise(px, size, 25.0, seed + 9, 2)
        bare = (BARE_MAX * t * t * (3 - 2 * t) * np.clip(0.4 + brk, 0, 1)).astype(np.float32)
        bright = bright * (1.0 - 0.06 * damp)
    return np.clip(vig, -1.0, 1.0).astype(np.float32), bright.astype(np.float32), bare


PAVED_GROUNDMODELS = ("ASPHALT", "ASPHALT_WET", "ASPHALT_OLD", "CONCRETE", "COBBLESTONE")
PAVED_COVER = 0.4            # a base map pixel this much paved takes the paved colour outright


def paved_materials(names, groundmodels=None):
    """Indices of paved terrain materials (roads, lot pads), by groundmodel or else by name."""
    gms = {str(k).lower(): v for k, v in (groundmodels or {}).items()}
    out = []
    for k, name in enumerate(names):
        gm = str(gms.get(str(name).lower()) or "").upper()
        low = str(name).lower()
        if gm in PAVED_GROUNDMODELS or (not gm and ("asphalt" in low or "concrete" in low)):
            out.append(k)
    return out


def terrain_base_maps(layers, colors, roughness, terrain_size, heightmap=None, px=None, seed=7331,
                      variation=True, flip=True, sun_azimuth=200.0, paved=()):
    """
    layers: (n, n) uint8 .ter layer map (index into the material list, rows as in the .ter).
    colors: (m, 3) material colours, 0..255; roughness: (m,) 0..1 per material.
    heightmap: editor heights in metres (rows as in the .ter, any resolution) for damp hollows, dry
    ridges, sun exposure and bare steep ground; None skips them.
    variation: grade the colours into a natural range (natural_color) and vary them (lush/dry tints,
    mottling, bare soil, wide soft transitions); False paints each material's colour as given.
    paved: material indices kept crisp (paved_materials): blended into their neighbours like the soft
    ground, a 4.5 m ramp or a 3.5 m median read as half grass wherever no road decal covers the terrain.
    Returns (RGB base colour image, L roughness image), px x px, flipped for BeamNG (see module doc);
    flip=False keeps the .ter row order (the Real preview samples it with world coordinates).
    """
    layers = np.asarray(layers)
    n = layers.shape[0]
    px = int(px or base_map_px(n))
    m = len(colors)
    cols = np.clip(np.asarray(colors, np.float64).reshape(-1, 3), 0, 255) if m else np.zeros((0, 3))
    default = (107, 102, 84)                     # anything unpainted: neutral earth
    if variation:
        cols = np.asarray([natural_color(c) for c in cols]).reshape(-1, 3)
        default = natural_color(default)
    rlut = np.full(256, 204, np.uint8)
    rlut[:m] = np.clip(np.asarray(roughness, np.float64) * 255.0, 0, 255).round().astype(np.uint8)
    cell = float(terrain_size) / max(px - 1, 1)
    soft = max(1.0 / cell, 0.6)

    def paint(table):
        lut = np.zeros((256, 3), np.uint8)
        lut[:] = np.clip(np.round(table[-1]), 0, 255).astype(np.uint8)
        lut[:m] = np.clip(np.round(table[:m]), 0, 255).astype(np.uint8)
        img = np.asarray(_resample(Image.fromarray(lut[layers], "RGB"), px), np.float32) / 255.0
        # Soften material edges by about a metre (the layer map is dithered at soft edges already),
        # plus a wide share so materials fade into each other over several metres
        out = ndimage.gaussian_filter(img, (soft, soft, 0))
        if variation:
            wide = max(6.0 / cell, soft)
            out = (1.0 - BLEND_WIDE) * out + BLEND_WIDE * ndimage.gaussian_filter(img, (wide, wide, 0))
        return out

    table = np.vstack([cols, [default]])
    rgb = paint(table)
    rough = np.asarray(_resample(Image.fromarray(rlut[layers], "L"), px), np.float32)
    rough = ndimage.gaussian_filter(rough, soft)

    if variation:
        lush_dry = [tints(c) for c in table]
        lush = paint(np.asarray([t[0] for t in lush_dry]))
        dry = paint(np.asarray([t[1] for t in lush_dry]))
        vig, bright, bare = _fields(heightmap, terrain_size, px, seed, sun_azimuth)
        up, down = np.clip(vig, 0, 1)[..., None], np.clip(-vig, 0, 1)[..., None]
        rgb = rgb + up * (lush - rgb) + down * (dry - rgb)
        rgb = rgb * bright[..., None]
        # Bare soil on steep vegetated ground (rock and soil materials keep their own colour)
        veg = paint(np.asarray([[vegetation_amount(c)] * 3 for c in table]))[..., :1]
        soil = np.asarray(natural_color(BARE_SOIL), np.float32) / 255.0
        a = bare[..., None] * veg
        rgb = rgb + a * (soil * bright[..., None] - rgb)
        rough = rough + bare * veg[..., 0] * (230.0 - rough)

    paved = [k for k in paved if 0 <= k < m]
    if paved:
        # Paved ground keeps its own colour: its coverage per pixel (area average, no blur) decides
        is_paved = np.isin(layers, paved)
        cover = np.asarray(_resample(Image.fromarray(is_paved.astype(np.float32), "F"), px), np.float32)
        w = np.clip(cover / PAVED_COVER, 0.0, 1.0)
        inside = np.maximum(cover, 1e-3)
        lut = np.zeros((256, 3), np.float32)
        lut[paved] = np.clip(table[paved], 0, 255)
        # area average of the paved colours alone, divided by the paved share
        pc = np.stack([np.asarray(_resample(Image.fromarray(lut[layers, c], "F"), px), np.float32)
                       for c in range(3)], axis=-1) / 255.0 / inside[..., None]
        if variation:
            pc = pc * bright[..., None]
        rgb = rgb + w[..., None] * (pc - rgb)
        rl = np.where(is_paved, rlut[layers], 0).astype(np.float32)
        pr = np.asarray(_resample(Image.fromarray(rl, "F"), px), np.float32) / inside
        rough = rough + w * (pr - rough)

    rgb8 = np.clip(rgb * 255.0, 0, 255).round().astype(np.uint8)
    rough8 = np.clip(rough, 0, 255).round().astype(np.uint8)
    if flip:
        rgb8, rough8 = rgb8[::-1], rough8[::-1]
    return Image.fromarray(np.ascontiguousarray(rgb8), "RGB"), Image.fromarray(np.ascontiguousarray(rough8), "L")
