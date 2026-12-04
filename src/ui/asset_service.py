"""
App-wide access to the BeamNG asset catalog: install/user folder settings, background scanning,
field validation and background thumbnails.
"""
import hashlib
import os
import threading
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from PIL import Image, ImageDraw
from PyQt6.QtCore import QObject, QThread, pyqtSignal, QStandardPaths, Qt
from PyQt6.QtGui import QImage, QPixmap, QIcon, QColor, QPainter

from src.assets.catalog import AssetCatalog, spec_kinds
from src.assets.install import find_install, find_user_folder
from src.assets.vfs import AssetVFS, discover_sources

THUMB = 96


def app_data_dir():
    d = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation)
    if not d:
        d = os.path.join(os.path.expanduser("~"), ".terrano")
    os.makedirs(d, exist_ok=True)
    return d


class _ScanThread(QThread):
    progress = pyqtSignal(int, int, str)
    done = pyqtSignal(object)

    def __init__(self, install, user, project_dir, cache_path):
        super().__init__()
        self.args = (install, user, project_dir)
        self.cache_path = cache_path
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def run(self):
        try:
            cat = AssetCatalog(AssetVFS(discover_sources(*self.args)))
            cat.scan(self.cache_path, progress=lambda i, n, label: self.progress.emit(i, n, label),
                     cancel=lambda: self._cancel)
        except Exception as e:     # never take the editor down over a bad mod zip
            print(f"Asset scan failed: {e}")
            cat = AssetCatalog()
        if not self._cancel:
            self.done.emit(cat)


# Bump when thumbnails are drawn differently (the disk cache is keyed on it)
THUMB_VERSION = 3


class AssetService(QObject):
    catalog_changed = pyqtSignal()
    scan_progress = pyqtSignal(int, int, str)
    thumbnail_ready = pyqtSignal(str)       # thumbnail key
    _deliver = pyqtSignal(str, object)      # worker thread -> GUI thread (queued)

    _instance = None

    def __init__(self, settings=None):
        super().__init__()
        AssetService._instance = self
        self.settings = settings
        self.catalog = AssetCatalog()
        self.scanned = False
        self.project_dir = None
        self._thread = None
        self._pending = False
        self._thumbs = {}               # key -> QIcon
        self._thumb_pending = set()
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="thumbs")
        self._thumb_lock = threading.Lock()
        self._deliver.connect(self._on_delivered, Qt.ConnectionType.QueuedConnection)

    @classmethod
    def instance(cls):
        return cls._instance

    # -- folders ---------------------------------------------------------------------------------
    def _setting(self, key):
        return str(self.settings.value(key, "") or "") if self.settings is not None else ""

    @property
    def install_dir(self):
        return self._setting("beamng/install_dir") or find_install()

    @property
    def user_dir(self):
        return self._setting("beamng/user_dir") or find_user_folder()

    def set_folders(self, install_dir, user_dir):
        if self.settings is not None:
            self.settings.setValue("beamng/install_dir", install_dir or "")
            self.settings.setValue("beamng/user_dir", user_dir or "")
        self.rescan()

    def set_project_dir(self, path):
        path = os.path.normpath(path) if path else None
        if path != self.project_dir:
            self.project_dir = path
            self.rescan()

    def cache_path(self):
        return os.path.join(app_data_dir(), "asset_index.json.gz")

    # -- scanning --------------------------------------------------------------------------------
    @property
    def scanning(self):
        return self._thread is not None

    def rescan(self):
        if self._thread is not None:
            self._pending = True
            self._thread.cancel()
            return
        self._pending = False
        t = _ScanThread(self.install_dir, self.user_dir, self.project_dir, self.cache_path())
        t.progress.connect(self.scan_progress)
        t.done.connect(self._on_scanned)
        t.finished.connect(self._on_thread_finished)
        self._thread = t
        t.start()

    def _on_scanned(self, catalog):
        old = self.catalog
        self.catalog = catalog
        self.scanned = True
        from src.assets import active
        active.set_catalog(catalog)       # model sizes for lot placement (Buildings nodes)
        with self._thumb_lock:
            self._thumbs.clear()
        try:
            old.vfs.close()
        except Exception:
            pass
        self.catalog_changed.emit()

    def _on_thread_finished(self):
        self._thread = None
        if self._pending:
            self.rescan()

    def wait(self, timeout_ms=600000):
        """Block until the running scan finishes (tests / scripts)."""
        if self._thread is not None:
            self._thread.wait(timeout_ms)
            from PyQt6.QtWidgets import QApplication
            QApplication.processEvents()

    def shutdown(self):
        if self._thread is not None:
            self._thread.cancel()
            self._thread.wait(5000)
        self._shut_down = True
        self._pool.shutdown(wait=False, cancel_futures=True)

    # -- validation ------------------------------------------------------------------------------
    def check(self, spec, value):
        """(status, asset): status is 'ok', 'mod' (needs a mod), 'missing', 'empty' or 'unscanned'."""
        value = str(value).strip()
        if not value:
            return "empty", None
        if not self.scanned:
            return "unscanned", None
        a = self.catalog.resolve(spec, value)
        if a is None and "forest_item" in str(spec):
            from src.trees.library import registered       # a project tree stands for its variants
            items = registered().get(value)
            a = self.catalog.resolve(spec, items[0]) if items else None
        if a is None:
            return "missing", None
        return ("mod" if a.is_mod else "ok"), a

    def check_list(self, spec, text, multi):
        values = [v.strip() for v in str(text).split(",")] if multi else [str(text).strip()]
        return [(v,) + self.check(spec, v) for v in values if v]

    # -- thumbnails ------------------------------------------------------------------------------
    def thumb_key(self, asset):
        return f"{asset.kind}|{asset.source_id}|{asset.vpath}|{asset.name}"

    def thumbnail(self, asset):
        """QIcon if ready; otherwise queue it (thumbnail_ready fires) and return None."""
        key = self.thumb_key(asset)
        with self._thumb_lock:
            icon = self._thumbs.get(key)
            if icon is not None or key in self._thumb_pending or getattr(self, "_shut_down", False):
                return icon
            self._thumb_pending.add(key)
        catalog = self.catalog
        fut = self._pool.submit(_render_thumbnail, catalog, asset, self._thumb_file(key, asset))
        fut.add_done_callback(lambda f, k=key: self._thumb_done(k, f))
        return None

    def _thumb_file(self, key, asset):
        sig = ""
        if asset.source is not None and asset.source.containers:
            c = asset.source.containers[0]
            s = c.signature()
            sig = str(s) if s else ""
        h = hashlib.sha1((f"v{THUMB_VERSION}|" + key + sig).encode("utf-8", "replace")).hexdigest()[:20]
        d = os.path.join(app_data_dir(), "thumbs")
        os.makedirs(d, exist_ok=True)
        return os.path.join(d, h + ".png")

    def _thumb_done(self, key, fut):
        # Runs in a worker thread: hand the image back to the GUI thread through a queued signal
        try:
            img = fut.result()
        except Exception:
            img = None
        self._deliver.emit(key, img)

    def _on_delivered(self, key, img):
        if img is None:
            icon = placeholder_icon()
        else:
            data = img.tobytes("raw", "RGBA")
            qimg = QImage(data, img.width, img.height, 4 * img.width, QImage.Format.Format_RGBA8888).copy()
            icon = QIcon(QPixmap.fromImage(qimg))
        with self._thumb_lock:
            self._thumbs[key] = icon
            self._thumb_pending.discard(key)
        self.thumbnail_ready.emit(key)


_placeholder = None


def placeholder_icon():
    global _placeholder
    if _placeholder is None:
        pm = QPixmap(THUMB, THUMB)
        pm.fill(QColor(58, 58, 58))
        p = QPainter(pm)
        p.setPen(QColor(120, 120, 120))
        p.drawRect(8, 8, THUMB - 17, THUMB - 17)
        p.drawLine(8, 8, THUMB - 9, THUMB - 9)
        p.drawLine(THUMB - 9, 8, 8, THUMB - 9)
        p.end()
        _placeholder = QIcon(pm)
    return _placeholder


# -- thumbnail rendering (worker threads, PIL only) -----------------------------------------------
def _render_thumbnail(catalog, asset, cache_file):
    if cache_file and os.path.exists(cache_file):
        try:
            return Image.open(cache_file).convert("RGBA")
        except Exception:
            pass
    img = None
    from src.assets.textures import load_texture
    if asset.kind in ("material", "terrain_material", "groundcover", "decal"):
        if asset.kind == "terrain_material":
            from src.assets.textures import terrain_preview
            tex = terrain_preview(catalog.vfs, asset, 256)
        else:
            tex = load_texture(catalog.vfs, catalog.preview_texture(asset), 256)
        if tex is not None:
            img = tex.convert("RGBA").resize((THUMB, THUMB), Image.Resampling.BILINEAR)
            bg = Image.new("RGBA", img.size, (58, 58, 58, 255))
            img = Image.alpha_composite(bg, img)
    elif asset.kind in ("shape", "forest_item", "prefab", "lot"):
        shape = display_shape(catalog, asset)
        if shape is not None:
            img = render_shape_image(catalog, shape, THUMB)
    if img is not None and cache_file:
        try:
            img.save(cache_file)
        except OSError:
            pass
    return img


def display_shape(catalog, asset):
    """The shape asset that stands for an asset in thumbnails and the preview: the shape itself, a forest
    item's shape, or the biggest model of a prefab or lot template."""
    if asset.kind == "shape":
        return asset
    if asset.kind == "forest_item":
        return catalog.shape(asset.meta.get("shape", ""))
    paths = []
    if asset.kind == "prefab":
        paths = list(asset.meta.get("shapes") or [])
    elif asset.kind == "lot":
        from src.settlements.lots import resolve_lot, prefab_objects
        t = resolve_lot(asset.name, catalog)
        for o in (t.objects if t is not None else []):
            if o.kind == "shape":
                paths.append(o.ref)
            elif o.kind == "prefab":
                paths += [q["shapeName"] for q in prefab_objects(catalog, o.ref) if q.get("shapeName")]
    shapes = [s for s in (catalog.shape(p) for p in paths) if s is not None]
    if not shapes:
        return None
    from src.exporters.beamng import shape_bounds

    def volume(s):
        b = shape_bounds(catalog, s.vpath)
        return 0.0 if b is None else float(np.prod(np.subtract(b[1], b[0])[:2]))
    return max(shapes, key=volume)


def model_for_shape(catalog, shape, lod="highest"):
    """Parsed ColladaModel for a shape asset (None for .cdae-only shapes or parse errors)."""
    from src.assets.collada import parse_collada
    if not shape.meta.get("dae", shape.vpath.lower().endswith(".dae")):
        return None
    vpath = shape.vpath if shape.vpath.lower().endswith(".dae") else shape.vpath.rsplit(".", 1)[0] + ".dae"
    try:
        return parse_collada(catalog.vfs.read(vpath), lod=lod)
    except Exception:
        return None


def part_texture_path(catalog, shape, part):
    """Texture vpath for a mesh part: the BeamNG Material (by name/mapTo) first, then the dae's image."""
    tex = catalog.material_texture(part.material, shape.level)
    if tex:
        return tex
    if part.image:
        img = part.image.replace("\\", "/")
        if img.startswith("/"):
            return img
        return os.path.normpath(os.path.join(os.path.dirname(shape.vpath), img)).replace("\\", "/")
    return None


def render_shape_image(catalog, shape, size=THUMB):
    """Software-rendered three-quarter view (painter's algorithm, flat shading) of a shape."""
    from src.assets.textures import average_color
    model = model_for_shape(catalog, shape)
    if model is None or not model.parts:
        return None
    tris, cols = [], []
    for part in model.parts:
        tex = part_texture_path(catalog, shape, part)
        c = average_color(catalog.vfs, tex) if tex else None
        c = c or part.color
        p = part.positions.reshape(-1, 3, 3)
        if len(p) > 40000:
            p = p[:: len(p) // 40000 + 1]
        tris.append(p)
        cols.append(np.repeat(np.array([c[:3]], np.float32), len(p), axis=0))
    tri = np.concatenate(tris).astype(np.float64)
    col = np.concatenate(cols)
    # View: azimuth 35 deg, elevation 25 deg; camera looks towards -view
    az, el = np.radians(35.0), np.radians(25.0)
    right = np.array([np.cos(az), np.sin(az), 0.0])
    fwd = np.array([-np.sin(az) * np.cos(el), np.cos(az) * np.cos(el), np.sin(el)])  # towards camera
    up = np.cross(right, fwd)              # z up stays up on screen
    mn, mx = tri.reshape(-1, 3).min(0), tri.reshape(-1, 3).max(0)
    centre = (mn + mx) / 2
    rel = tri - centre
    sx, sy, depth = rel @ right, rel @ up, rel @ fwd
    extent = max(np.ptp(sx), np.ptp(sy), 1e-6)
    scale = (size * 0.86) / extent
    px = size / 2 + sx * scale
    py = size / 2 - sy * scale
    n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-12)
    light = np.array([0.4, -0.3, 0.85])
    light /= np.linalg.norm(light)
    shade = 0.35 + 0.65 * np.abs(n @ light)
    order = np.argsort(depth.mean(1))       # far to near
    img = Image.new("RGBA", (size, size), (58, 58, 58, 255))
    draw = ImageDraw.Draw(img)
    rgb = np.clip(col * shade[:, None] * 255.0, 0, 255).astype(np.uint8)
    for i in order:
        c = tuple(int(v) for v in rgb[i]) + (255,)
        draw.polygon([(px[i, 0], py[i, 0]), (px[i, 1], py[i, 1]), (px[i, 2], py[i, 2])], fill=c)
    return img
