"""
Hand-picked pictures and spawn points for File > Create BeamNG Level (Qt-free).

`LevelMedia` is kept on the root TerrainEntity (`root.level_media`) and saved with the project:
- `previews`: the level's pictures in the level selector, in order (the first is the default picture).
- `spawns`: spawn points, in order (the first is the default spawn, `spawn_default`); each is listed in
  info.json `spawnPoints` with its own picture.
A picture (`Shot`) is a Real preview camera, an image, or both: a captured shot keeps its camera and a
snapshot, and is re-rendered from the camera at Create Level (so it shows the latest terrain) unless
`rerender` is off; an imported image has no camera. Images are 800x600 JPEG bytes in `LevelMedia.images`
(keyed by the shot id) and are saved to `<project>/level_media/<id>.jpg`.
Coordinates are BeamNG's frame: x east, y north, origin at the terrain corner.
"""
import copy
import io
import os
import re
import uuid
from dataclasses import dataclass, field

MEDIA_DIR = "level_media"
PREVIEW_SIZE = (800, 600)        # what stock levels ship (src/preview/snapshot.PREVIEW_SIZE)
JPEG_QUALITY = 92


def _new_id():
    return uuid.uuid4().hex[:12]


@dataclass
class Shot:
    id: str = field(default_factory=_new_id)
    camera: dict = None              # dataclasses.asdict(preview.camera.Camera) or None (imported image)
    rerender: bool = True            # re-render from the camera at Create Level (else keep the image)

    def to_data(self):
        return {"id": self.id, "camera": copy.deepcopy(self.camera), "rerender": bool(self.rerender)}

    @classmethod
    def from_data(cls, d):
        if not isinstance(d, dict):
            return None
        cam = d.get("camera")
        return cls(id=str(d.get("id") or _new_id()), camera=dict(cam) if isinstance(cam, dict) else None,
                   rerender=bool(d.get("rerender", True)))

    def renders(self):
        """True when Create Level renders this shot (it has a camera and re-rendering is on)."""
        return self.camera is not None and self.rerender


@dataclass
class Spawn:
    id: str = field(default_factory=_new_id)
    name: str = "Spawn"
    x: float = 0.0                   # BeamNG frame
    y: float = 0.0
    heading: float = 0.0             # degrees clockwise from north (+y)
    shot: Shot = None                # None = automatic eye-height view at the spawn

    def to_data(self):
        return {"id": self.id, "name": self.name, "x": float(self.x), "y": float(self.y),
                "heading": float(self.heading), "shot": self.shot.to_data() if self.shot else None}

    @classmethod
    def from_data(cls, d):
        if not isinstance(d, dict):
            return None
        try:
            return cls(id=str(d.get("id") or _new_id()), name=str(d.get("name") or "Spawn"),
                       x=float(d.get("x", 0.0)), y=float(d.get("y", 0.0)), heading=float(d.get("heading", 0.0)),
                       shot=Shot.from_data(d.get("shot")))
        except (TypeError, ValueError):
            return None


class LevelMedia:
    def __init__(self, previews=None, spawns=None, images=None):
        self.previews = list(previews or [])
        self.spawns = list(spawns or [])
        self.images = dict(images or {})     # shot id -> JPEG bytes

    def is_empty(self):
        return not self.previews and not self.spawns

    def shots(self):
        """Every shot: previews, then the spawns' pictures."""
        return list(self.previews) + [s.shot for s in self.spawns if s.shot is not None]

    def find(self, item_id):
        """The preview Shot or Spawn with this id (None if there is none)."""
        for it in list(self.previews) + list(self.spawns):
            if it.id == item_id:
                return it
        return None

    def image(self, shot):
        """PIL image of a shot's stored picture, or None."""
        data = self.images.get(shot.id) if shot is not None else None
        if not data:
            return None
        from PIL import Image
        try:
            return Image.open(io.BytesIO(data)).convert("RGB")
        except Exception:
            return None

    def set_image(self, shot, img):
        """Store a PIL image as the shot's picture (fitted to 800x600)."""
        self.images[shot.id] = jpeg_bytes(fit_image(img))

    def prune(self):
        """Drop images that no shot refers to."""
        ids = {s.id for s in self.shots()}
        self.images = {k: v for k, v in self.images.items() if k in ids}

    # -- data ------------------------------------------------------------------------------------
    def to_data(self):
        return {"previews": [s.to_data() for s in self.previews], "spawns": [s.to_data() for s in self.spawns]}

    @classmethod
    def from_data(cls, d, images=None):
        d = d if isinstance(d, dict) else {}
        previews = [s for s in (Shot.from_data(x) for x in d.get("previews") or []) if s is not None]
        spawns = [s for s in (Spawn.from_data(x) for x in d.get("spawns") or []) if s is not None]
        return cls(previews, spawns, images)

    def snapshot(self):
        """(data, images) for undo: images are immutable bytes, so a shallow dict copy is enough."""
        return self.to_data(), dict(self.images)

    def restore(self, snap):
        data, images = snap
        other = LevelMedia.from_data(copy.deepcopy(data), images)
        self.previews, self.spawns, self.images = other.previews, other.spawns, dict(images)

    def copy(self):
        m = LevelMedia()
        m.restore(self.snapshot())
        return m

    # -- files -----------------------------------------------------------------------------------
    def save(self, project_path):
        """Write the images to <project>/level_media/<id>.jpg and remove the ones no longer used."""
        self.prune()
        folder = os.path.join(project_path, MEDIA_DIR)
        if not self.images and not os.path.isdir(folder):
            return
        os.makedirs(folder, exist_ok=True)
        for sid, data in self.images.items():
            p = os.path.join(folder, f"{sid}.jpg")
            try:
                if os.path.exists(p) and os.path.getsize(p) == len(data):
                    with open(p, "rb") as f:
                        if f.read() == data:
                            continue
            except OSError:
                pass
            with open(p, "wb") as f:
                f.write(data)
        for name in os.listdir(folder):
            stem, ext = os.path.splitext(name)
            if ext.lower() == ".jpg" and stem not in self.images:
                try:
                    os.remove(os.path.join(folder, name))
                except OSError:
                    pass

    def load(self, project_path):
        """Read the shots' images from <project>/level_media/."""
        folder = os.path.join(project_path, MEDIA_DIR)
        self.images = {}
        for shot in self.shots():
            p = os.path.join(folder, f"{shot.id}.jpg")
            if os.path.exists(p):
                with open(p, "rb") as f:
                    self.images[shot.id] = f.read()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def fit_image(img, size=PREVIEW_SIZE):
    """Centre-crop a PIL image to the aspect of `size` and resize it (RGB)."""
    from PIL import Image
    img = img.convert("RGB")
    w, h = img.size
    tw, th = size
    target = tw / th
    if w / h > target:              # too wide: crop the sides
        nw = max(int(round(h * target)), 1)
        x0 = (w - nw) // 2
        img = img.crop((x0, 0, x0 + nw, h))
    elif w / h < target:            # too tall: crop top and bottom
        nh = max(int(round(w / target)), 1)
        y0 = (h - nh) // 2
        img = img.crop((0, y0, w, y0 + nh))
    if img.size != tuple(size):
        img = img.resize(tuple(size), Image.Resampling.LANCZOS)
    return img


def jpeg_bytes(img, quality=JPEG_QUALITY):
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=quality)
    return buf.getvalue()


def load_image_file(path):
    """An image file fitted to 800x600 (PIL RGB)."""
    from PIL import Image
    with Image.open(path) as img:
        return fit_image(img)


def _slug(text):
    s = re.sub(r"[^a-z0-9_]+", "_", str(text).strip().lower()).strip("_")
    return s or "spawn"


def spawn_object_names(spawns):
    """SpawnSphere object names, one per spawn: the first is `spawn_default`, the others
    `spawn_<name>` (made unique)."""
    names, used = [], {"spawn_default"}
    for i, sp in enumerate(spawns):
        if i == 0:
            names.append("spawn_default")
            continue
        base = f"spawn_{_slug(sp.name)}"
        n, k = base, 2
        while n in used:
            n, k = f"{base}_{k}", k + 1
        used.add(n)
        names.append(n)
    return names


def camera_to_dict(cam):
    from dataclasses import asdict
    d = asdict(cam)
    for k in ("center", "position"):
        d[k] = [float(v) for v in d[k]]
    return d


def camera_from_dict(d):
    from src.preview.camera import Camera
    cam = Camera()
    for k, v in (d or {}).items():
        if hasattr(cam, k):
            setattr(cam, k, tuple(v) if isinstance(v, list) else v)
    return cam
