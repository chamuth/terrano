"""Texture loading through the VFS (DDS/PNG/JPG via Pillow) with a small in-memory LRU."""
import io
import threading
from collections import OrderedDict

import numpy as np
from PIL import Image

_cache = OrderedDict()
_lock = threading.Lock()
_CACHE_MAX = 96


def load_texture(vfs, vpath, max_size=512):
    """RGBA PIL image (downscaled to max_size) for a texture vpath, or None."""
    if not vpath:
        return None
    key = (id(vfs), str(vpath).lower(), max_size)
    with _lock:
        img = _cache.get(key)
        if img is not None:
            _cache.move_to_end(key)
            return img
    try:
        data = vfs.read(vpath)
        img = Image.open(io.BytesIO(data))
        img.draft("RGBA", (max_size, max_size))     # cheap downscale for JPEG
        img = img.convert("RGBA")
        if max(img.size) > max_size:
            img.thumbnail((max_size, max_size), Image.Resampling.BILINEAR)
    except Exception:
        return None
    with _lock:
        _cache[key] = img
        while len(_cache) > _CACHE_MAX:
            _cache.popitem(last=False)
    return img


def texture_array(vfs, vpath, max_size=512):
    """(h, w, 4) uint8 array or None."""
    img = load_texture(vfs, vpath, max_size)
    return None if img is None else np.asarray(img)


def average_color(vfs, vpath):
    img = load_texture(vfs, vpath, 64)
    if img is None:
        return None
    a = np.asarray(img, np.float32).reshape(-1, 4) / 255.0
    w = a[:, 3]
    if w.sum() < 1e-3:      # fully transparent (or no alpha meaning): plain mean
        return tuple(float(x) for x in a.mean(0))
    rgb = (a[:, :3] * w[:, None]).sum(0) / w.sum()   # leaves: ignore transparent texels
    return (float(rgb[0]), float(rgb[1]), float(rgb[2]), 1.0)


def terrain_preview(vfs, asset, max_size=256):
    """A terrain material as it looks in game: the detail map (a neutral grey overlay) tinted with
    the average colour of the material's base map, where its colour lives."""
    img = load_texture(vfs, asset.preview_texture(), max_size)
    base = asset.meta.get("base")
    if img is None or not base or base == asset.preview_texture():
        return img
    col = average_color(vfs, base)
    if col is None:
        return img
    a = np.asarray(img.convert("RGBA"), np.float32)
    mean = a[..., :3].reshape(-1, 3).mean(0)
    lum = a[..., :3].mean(-1, keepdims=True) / max(float(mean.mean()), 1.0)    # detail variation ~1
    a[..., :3] = np.clip(lum * np.asarray(col[:3], np.float32) * 255.0, 0, 255)
    from PIL import Image
    return Image.fromarray(a.astype(np.uint8), "RGBA")


def clear_cache():
    with _lock:
        _cache.clear()
