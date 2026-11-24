"""
Virtual file system over BeamNG content, mirroring how the game mounts it.

Every file is addressed by its virtual path (vpath) such as `levels/italy/art/shapes/x.dae`,
`art/shapes/...` or `assets/materials/...` (stored without the leading '/', compared lower-case).
Containers are zip files (whose member names already are vpaths) or folders mounted at a prefix.
Sources group containers for browsing: the project, each user level, each mod, the game's common
content and each official level. When two sources provide the same vpath the higher priority wins
(project > user levels > mods > game), like mods overriding game files in BeamNG.

`.link` files (`{"path": "/assets/..."}`) redirect to shared assets and are followed on lookup.
"""
import glob
import json
import os
import threading
import zipfile
from dataclasses import dataclass, field

SOURCE_PRIORITY = {"project": 0, "user_level": 1, "mod": 2, "game": 3}
INDEX_TOPS = ("levels/", "art/", "assets/", "core/", "terrano_project/")
INDEX_EXTS = {".dae", ".cdae", ".dds", ".png", ".jpg", ".jpeg", ".tga", ".link", ".json", ".cs", ".prefab",
              ".ogg", ".wav", ".flac"}
TEXTURE_EXTS = (".dds", ".png", ".jpg", ".jpeg", ".tga")
# Project resources live under <project>/assets and are addressed as terrano_project/...; the level
# exporter copies them into the level and rewrites the prefix to /levels/<id>/art/terrano/.
PROJECT_PREFIX = "terrano_project/"


def norm(vpath):
    """Canonical lookup key: forward slashes, no leading '/', lower-case."""
    p = str(vpath).replace("\\", "/").strip()
    while p.startswith("/"):
        p = p[1:]
    while "//" in p:
        p = p.replace("//", "/")
    return p.lower()


def display_path(vpath):
    """vpath as BeamNG writes it (leading '/')."""
    p = str(vpath).replace("\\", "/")
    return p if p.startswith("/") else "/" + p


def level_of(vpath):
    """Level id for levels/<id>/... paths, else None (common content)."""
    p = norm(vpath)
    if p.startswith("levels/"):
        parts = p.split("/")
        if len(parts) > 2:
            return parts[1]
    return None


def indexable(vpath_lower):
    return vpath_lower.startswith(INDEX_TOPS) and os.path.splitext(vpath_lower)[1] in INDEX_EXTS


@dataclass(eq=False)
class Container:
    path: str
    is_zip: bool
    prefix: str = ""            # vpath prefix for folder containers
    source: "Source" = None

    def signature(self):
        """(mtime, size) used to validate the scan cache; folders are always rescanned (None)."""
        if not self.is_zip:
            return None
        try:
            st = os.stat(self.path)
            return [int(st.st_mtime), st.st_size]
        except OSError:
            return None

    def list_files(self):
        """[(vpath, member)] of indexable files."""
        out = []
        if self.is_zip:
            try:
                with zipfile.ZipFile(self.path) as zf:
                    for name in zf.namelist():
                        if not name.endswith("/") and indexable(name.lower()):
                            out.append((name, name))
            except (OSError, zipfile.BadZipFile):
                pass
            return out
        for dirpath, dirs, files in os.walk(self.path):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for f in files:
                rel = os.path.relpath(os.path.join(dirpath, f), self.path).replace("\\", "/")
                vpath = self.prefix + rel
                if indexable(vpath.lower()):
                    out.append((vpath, rel))
        return out


@dataclass(eq=False)
class Source:
    id: str                     # "project", "game:common", "game:italy", "mod:<name>", "user_level:<name>"
    label: str
    kind: str                   # project | user_level | mod | game
    level: str = None           # level id for level sources
    containers: list = field(default_factory=list)

    @property
    def priority(self):
        return SOURCE_PRIORITY.get(self.kind, 9)

    def add(self, path, is_zip, prefix=""):
        c = Container(os.path.normpath(path), is_zip, prefix, self)
        self.containers.append(c)
        return c


def discover_sources(install=None, user=None, project_dir=None):
    """Sources for a game install folder, a user folder and a project folder (each optional)."""
    sources = []
    if project_dir and os.path.isdir(os.path.join(project_dir, "assets")):
        s = Source("project", "Project", "project")
        s.add(os.path.join(project_dir, "assets"), False, PROJECT_PREFIX)
        sources.append(s)
    if user and os.path.isdir(user):
        lv = os.path.join(user, "levels")
        if os.path.isdir(lv):
            for name in sorted(os.listdir(lv)):
                p = os.path.join(lv, name)
                if os.path.isdir(p):
                    s = Source(f"user_level:{name}", name, "user_level", level=name.lower())
                    s.add(p, False, f"levels/{name}/")
                    sources.append(s)
        mods = os.path.join(user, "mods")
        if os.path.isdir(mods):
            zips = sorted(glob.glob(os.path.join(mods, "*.zip")) + glob.glob(os.path.join(mods, "repo", "*.zip")))
            for z in zips:
                stem = os.path.splitext(os.path.basename(z))[0]
                s = Source(f"mod:{stem}", stem, "mod")
                s.add(z, True)
                sources.append(s)
            unpacked = os.path.join(mods, "unpacked")
            if os.path.isdir(unpacked):
                for name in sorted(os.listdir(unpacked)):
                    p = os.path.join(unpacked, name)
                    if os.path.isdir(p):
                        s = Source(f"mod:{name}", name, "mod")
                        s.add(p, False, "")
                        sources.append(s)
    if install and os.path.isdir(os.path.join(install, "content")):
        content = os.path.join(install, "content")
        common = Source("game:common", "Common Content", "game")
        for z in sorted(glob.glob(os.path.join(install, "*.zip"))):     # gameengine.zip: art/, core/
            common.add(z, True)
        for z in sorted(glob.glob(os.path.join(content, "*.zip"))):
            common.add(z, True)
        for z in sorted(glob.glob(os.path.join(content, "assets", "**", "*.zip"), recursive=True)):
            common.add(z, True)
        sources.append(common)
        for z in sorted(glob.glob(os.path.join(content, "levels", "*.zip"))):
            stem = os.path.splitext(os.path.basename(z))[0]
            s = Source(f"game:{stem}", stem, "game", level=stem.lower())
            s.add(z, True)
            sources.append(s)
    return sources


class AssetVFS:
    def __init__(self, sources=()):
        self.sources = []
        self._index = {}            # norm vpath -> (container, member, vpath)
        self._zips = {}             # path -> (ZipFile, lock)
        self._zip_lock = threading.Lock()
        for s in sources:
            self.add_source(s)

    def add_source(self, source):
        self.sources.append(source)
        self.sources.sort(key=lambda s: s.priority)

    @property
    def containers(self):
        return [c for s in self.sources for c in s.containers]

    def source(self, source_id):
        return next((s for s in self.sources if s.id == source_id), None)

    def mount(self, container, files):
        """Add a container's [(vpath, member)] to the index, respecting source priority."""
        prio = container.source.priority if container.source else 9
        for vpath, member in files:
            key = vpath.lower()
            cur = self._index.get(key)
            if cur is None or (cur[0].source.priority if cur[0].source else 9) > prio:
                self._index[key] = (container, member, vpath)

    def clear_index(self):
        self._index.clear()

    def __len__(self):
        return len(self._index)

    # -- lookup ----------------------------------------------------------------------------------
    def entry(self, vpath, follow_links=True, _depth=0):
        """(container, member, vpath) for a vpath, following .link files and texture-extension aliases."""
        key = norm(vpath)
        hit = self._index.get(key)
        if hit is not None:
            return hit
        if not follow_links or _depth > 4:
            return None
        link = self._index.get(key + ".link")
        if link is not None:
            target = self._link_target(link)
            if target:
                return self.entry(target, True, _depth + 1)
        # BeamNG materials often name a .png that ships as .dds (or the reverse), or omit the extension
        base, ext = os.path.splitext(key)
        if ext == "" or ext not in TEXTURE_EXTS and not ext.endswith(".link"):
            for alt in TEXTURE_EXTS:
                hit = self._index.get(key + alt)
                if hit is not None:
                    return hit
        if ext in TEXTURE_EXTS:
            for alt in TEXTURE_EXTS:
                if alt != ext:
                    hit = self._index.get(base + alt) or None
                    if hit is None and (base + alt + ".link") in self._index:
                        return self.entry(base + alt, True, _depth + 1)
                    if hit is not None:
                        return hit
        return None

    def _link_target(self, entry):
        try:
            data = json.loads(self._read_entry(entry).decode("utf-8-sig", errors="replace"))
            return data.get("path")
        except (ValueError, OSError, AttributeError):
            return None

    def exists(self, vpath):
        return self.entry(vpath) is not None

    def source_of(self, vpath):
        e = self.entry(vpath)
        return e[0].source if e else None

    def read(self, vpath):
        e = self.entry(vpath)
        if e is None:
            raise FileNotFoundError(vpath)
        return self._read_entry(e)

    def read_member(self, container, member):
        return self._read_entry((container, member, None))

    def _read_entry(self, entry):
        container, member, _ = entry
        if not container.is_zip:
            with open(os.path.join(container.path, member), "rb") as f:
                return f.read()
        with self._zip_lock:
            zf_lock = self._zips.get(container.path)
            if zf_lock is None:
                zf_lock = (zipfile.ZipFile(container.path), threading.Lock())
                self._zips[container.path] = zf_lock
        zf, lock = zf_lock
        with lock:
            return zf.read(member)

    def local_path(self, vpath):
        """Filesystem path for a vpath stored in a folder container (None inside zips)."""
        e = self.entry(vpath)
        if e and not e[0].is_zip:
            return os.path.join(e[0].path, e[1])
        return None

    def files(self, source_id=None, exts=None):
        """Iterate winning (vpath, container) pairs, optionally filtered by source and extensions."""
        for key, (c, _member, vpath) in self._index.items():
            if source_id is not None and (c.source is None or c.source.id != source_id):
                continue
            if exts is not None and not key.endswith(exts):
                continue
            yield vpath, c

    def close(self):
        with self._zip_lock:
            for zf, _lock in self._zips.values():
                try:
                    zf.close()
                except Exception:
                    pass
            self._zips.clear()
