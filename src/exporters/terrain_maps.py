"""
Terrain-wide base maps for new BeamNG levels.

BeamNG's terrain shader takes the colour from each material's base map (detail maps are neutral grey
overlays), tiled every `*BaseTexSize` metres. Stock levels (small_island, johnson_valley) point every
material at the same whole-terrain maps (`t_terrain_base_b.png` etc., 2048 or 4096 px, BaseTexSize =
terrain size), so the colour varies across the terrain instead of one flat colour per material.

`terrain_base_maps` builds those maps from the exported layer map: each pixel takes its material's
colour and roughness, the material edges are softened, and the albedo gets slow variation that isn't
lighting (no hillshade - the engine lights the terrain): low-frequency brightness and warmth noise,
darker damp hollows and drainage lines, lighter dry ridges.

Orientation (measured on small_island and johnson_valley: the layer map explains half the base map's
variance one way round, ~1% any other): image row 0 is the terrain's last .ter row (largest y), i.e.
the image is the .ter grid flipped vertically.
"""
import numpy as np
from PIL import Image
from scipy import ndimage

BASE_MAP_MAX_PX = 2048       # stock levels use 2048 (small maps) or 4096; 2048 keeps ~1-2 m per pixel
BASE_MAP_MIN_PX = 512

# Albedo variation (fractions of the material colour)
NOISE_BRIGHTNESS = 0.07      # low-frequency patchiness
NOISE_WARMTH = 0.035         # drier/warmer vs. cooler patches
DAMP_DARKEN = 0.10           # wet hollows and drainage lines
RIDGE_LIGHTEN = 0.05         # dry convex ground


def base_map_px(n):
    """Base map size for an n x n export grid: a power of two, at most BASE_MAP_MAX_PX."""
    p = 2 ** int(np.ceil(np.log2(max(int(n), 1))))
    return int(min(max(p, BASE_MAP_MIN_PX), BASE_MAP_MAX_PX))


def _resample(img_mode_l_or_rgb, px):
    """Area average when shrinking (keeps the dithered material blends), bilinear when growing."""
    w = img_mode_l_or_rgb.size[0]
    return img_mode_l_or_rgb.resize((px, px), Image.Resampling.BOX if w >= px else Image.Resampling.BILINEAR)


def _variation(heightmap, terrain_size, px, seed):
    """(brightness factor, warmth) fields, px x px, in .ter row order."""
    from src.core.foliage import fbm_noise, moisture_field
    size = float(terrain_size)
    bright = fbm_noise(px, size, 260.0, seed, octaves=4)
    warm = fbm_noise(px, size, 420.0, seed + 1, octaves=3)
    factor = 1.0 + NOISE_BRIGHTNESS * np.clip(bright, -2.5, 2.5) / 2.5
    warmth = NOISE_WARMTH * np.clip(warm, -2.5, 2.5) / 2.5

    if heightmap is not None:
        hm = np.asarray(heightmap, np.float32)
        h = np.asarray(Image.fromarray(hm, "F").resize((px, px), Image.Resampling.BILINEAR), np.float32)
        cell = size / max(px - 1, 1)
        # Convexity at ~25 m: ridges positive, hollows negative (curvature in 1/m, normalised)
        sigma = max(25.0 / cell, 1.0)
        lap = ndimage.gaussian_laplace(h.astype(np.float64), sigma) / (cell * cell)
        scale = np.percentile(np.abs(lap), 95)
        convex = np.clip(-lap / scale, -1.0, 1.0) if scale > 0 else np.zeros_like(lap)
        wet = moisture_field(hm)
        wet = np.asarray(Image.fromarray(wet, "F").resize((px, px), Image.Resampling.BILINEAR), np.float32)
        damp = np.clip(np.maximum(wet, -convex), 0.0, 1.0)
        factor = factor * (1.0 - DAMP_DARKEN * damp) * (1.0 + RIDGE_LIGHTEN * np.clip(convex, 0.0, 1.0))
        warmth = warmth - 0.5 * NOISE_WARMTH * damp      # damp ground is a little cooler
    return factor.astype(np.float32), warmth.astype(np.float32)


def terrain_base_maps(layers, colors, roughness, terrain_size, heightmap=None, px=None, seed=7331,
                      variation=True, flip=True):
    """
    layers: (n, n) uint8 .ter layer map (index into the material list, rows as in the .ter).
    colors: (m, 3) material colours, 0..255; roughness: (m,) 0..1 per material.
    heightmap: editor heights in metres (rows as in the .ter, any resolution) for damp hollows and
    ridges; None skips them.
    Returns (RGB base colour image, L roughness image), px x px, flipped for BeamNG (see module doc);
    flip=False keeps the .ter row order (the Real preview samples it with world coordinates).
    """
    layers = np.asarray(layers)
    n = layers.shape[0]
    px = int(px or base_map_px(n))
    m = len(colors)
    lut = np.zeros((256, 3), np.uint8)
    lut[:] = (107, 102, 84)                      # anything unpainted: neutral earth
    lut[:m] = np.clip(np.asarray(colors, np.float64), 0, 255).round().astype(np.uint8)
    rlut = np.full(256, 204, np.uint8)
    rlut[:m] = np.clip(np.asarray(roughness, np.float64) * 255.0, 0, 255).round().astype(np.uint8)

    rgb = np.asarray(_resample(Image.fromarray(lut[layers], "RGB"), px), np.float32) / 255.0
    rough = np.asarray(_resample(Image.fromarray(rlut[layers], "L"), px), np.float32)
    # Soften material edges by about a metre (the layer map is dithered at soft edges already)
    cell = float(terrain_size) / max(px - 1, 1)
    soft = max(1.0 / cell, 0.6)
    rgb = ndimage.gaussian_filter(rgb, (soft, soft, 0))
    rough = ndimage.gaussian_filter(rough, soft)

    if variation:
        factor, warmth = _variation(heightmap, terrain_size, px, seed)
        rgb = rgb * factor[..., None]
        rgb[..., 0] *= 1.0 + warmth
        rgb[..., 2] *= 1.0 - warmth

    rgb8 = np.clip(rgb * 255.0, 0, 255).round().astype(np.uint8)
    rough8 = np.clip(rough, 0, 255).round().astype(np.uint8)
    if flip:
        rgb8, rough8 = rgb8[::-1], rough8[::-1]
    return Image.fromarray(np.ascontiguousarray(rgb8), "RGB"), Image.fromarray(np.ascontiguousarray(rough8), "L")
