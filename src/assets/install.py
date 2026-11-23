"""
Locate the BeamNG.drive install (game content) and the user folder (mods, user levels).

The launcher writes `%LOCALAPPDATA%/BeamNG/BeamNG.drive.ini` with `installPath = ...` (UTF-8 with BOM).
The user folder is `%LOCALAPPDATA%/BeamNG/BeamNG.drive/current` on recent versions, and
`%LOCALAPPDATA%/BeamNG.drive/<version>` on older ones.
"""
import os
import re

STEAM_DEFAULTS = [
    r"C:\Program Files (x86)\Steam\steamapps\common\BeamNG.drive",
    r"C:\Program Files\Steam\steamapps\common\BeamNG.drive",
    os.path.expanduser("~/.steam/steam/steamapps/common/BeamNG.drive"),
]


def _local_appdata():
    return os.environ.get("LOCALAPPDATA") or os.path.expanduser("~/AppData/Local")


def is_install(path):
    return bool(path) and os.path.isdir(os.path.join(path, "content"))


def find_install():
    """Game folder (contains content/), or None."""
    ini = os.path.join(_local_appdata(), "BeamNG", "BeamNG.drive.ini")
    try:
        with open(ini, encoding="utf-8-sig", errors="replace") as f:
            for line in f:
                m = re.match(r"\s*installPath\s*=\s*(.+?)\s*$", line)
                if m and is_install(m.group(1)):
                    return os.path.normpath(m.group(1))
    except OSError:
        pass
    for p in STEAM_DEFAULTS:
        if is_install(p):
            return os.path.normpath(p)
    return None


def _version_key(name):
    return tuple(int(x) for x in re.findall(r"\d+", name)) or (0,)


def find_user_folder():
    """User folder (contains mods/ and levels/), or None."""
    base = _local_appdata()
    current = os.path.join(base, "BeamNG", "BeamNG.drive", "current")
    if os.path.isdir(current):
        return os.path.normpath(current)
    old = os.path.join(base, "BeamNG.drive")
    if os.path.isdir(old):
        versions = [d for d in os.listdir(old) if re.match(r"^\d+\.\d+", d) and os.path.isdir(os.path.join(old, d))]
        if versions:
            return os.path.normpath(os.path.join(old, max(versions, key=_version_key)))
    return None
