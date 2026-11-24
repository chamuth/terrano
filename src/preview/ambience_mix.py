"""
What the Real preview should sound like at a listener position (Qt-free; src/ui/ambience_player.py plays it).

FMOD events only play in the game, so each part of an Ambience node uses a stand-in sample (the node's
Preview Sounds, by default loops from the game's art_sound.zip) mixed the way the game places them:
  - zone beds: non-positional, crossfaded over BED_FADE metres at zone borders, quieter high above the
    ground (2D ambience, as the SFXSpaces);
  - wind in the trees: one source at the density-weighted centre of the forest within WIND_RADIUS of the
    listener, louder in denser forest (audioForest.lua's single blended emitter);
  - rivers: one source at the closest point of the nearest ribbon, loudness from width and speed
    (audioRibbon.lua's centre emitter);
  - shores: the nearest SHORE_VOICES emitters within their max distance.
Positions are BeamNG frame (x east, y north, z up, origin at the terrain corner), like the Real view.
"""
from dataclasses import dataclass

import numpy as np

from src.core.ambience import ZONE_CLASSES, FOREST_GRID_CELL

BED_FADE = 80.0          # m: zone beds crossfade over this distance outside a zone
BED_GAIN = 0.55
ALTITUDE_FADE = (60.0, 600.0)   # m above the ground: beds and wind fade from full to ALTITUDE_FLOOR
ALTITUDE_FLOOR = 0.2
WIND_RADIUS = 90.0
WIND_FULL = 120.0        # weighted trees (class weight x falloff) within WIND_RADIUS for full wind
WIND_GAIN = 0.8
RIVER_GAIN = 0.9
RIVER_MAX = 450.0        # m: rivers are silent beyond this
SHORE_GAIN = 0.8
SHORE_VOICES = 2


@dataclass
class Voice:
    key: str                 # stable per source slot (the player keeps one sound per key)
    sample: str              # virtual path of the sample
    pos: tuple = None        # BeamNG xyz, None = non-positional
    gain: float = 0.0


def _rect_distance(rects, x, y):
    """Distance from (x, y) to each rectangle (k, 4: x0, y0, x1, y1); 0 inside."""
    dx = np.maximum(np.maximum(rects[:, 0] - x, x - rects[:, 2]), 0.0)
    dy = np.maximum(np.maximum(rects[:, 1] - y, y - rects[:, 3]), 0.0)
    return np.hypot(dx, dy)


def _closest_on_polyline(pts, p):
    """(distance, point) from p to a 3D polyline (n, 3)."""
    a, b = pts[:-1], pts[1:]
    ab = b - a
    t = np.clip(np.einsum("ij,ij->i", p - a, ab) / np.maximum(np.einsum("ij,ij->i", ab, ab), 1e-9), 0.0, 1.0)
    q = a + ab * t[:, None]
    d = np.linalg.norm(q - p, axis=1)
    i = int(np.argmin(d))
    return float(d[i]), q[i], i


class _Source:
    """One Ambience node's data in the BeamNG frame."""

    def __init__(self, ent, size):
        amb = ent.ambience
        h = size / 2.0
        self.id = ent.id
        self.zones = {}
        for cls, x0, z0, x1, z1 in amb.zones:
            self.zones.setdefault(cls, []).append((x0 + h, z0 + h, x1 + h, z1 + h))
        self.zones = {c: np.array(r, np.float64) for c, r in self.zones.items()}
        self.samples = {c: ent.preview_sound(c) for c in ZONE_CLASSES}
        self.wind_sample, self.river_sample, self.shore_sample = (ent.preview_sound(k) for k in
                                                                  ("Wind", "River", "Shore"))
        self.forest = amb.forest_grid
        self.rivers = []
        for rb in amb.ribbons:
            c = rb.centre().astype(np.float64)
            pts = np.column_stack([c[:, 0] + h, c[:, 1] + h, rb.z.astype(np.float64)])
            if len(pts) >= 2:
                loud = float(np.clip(np.sqrt(np.mean(rb.widths()) / 15.0) * rb.speed, 0.3, 2.0))
                self.rivers.append((pts, loud, rb.widths().astype(np.float64)))
        sh = np.asarray(amb.shores, np.float64).reshape(-1, 3)
        self.shores = np.column_stack([sh[:, 0] + h, sh[:, 2] + h, sh[:, 1]]) if len(sh) else np.zeros((0, 3))
        self.shore_ref = float(ent.get_property("Shore Reference Distance"))
        self.shore_max = float(ent.get_property("Shore Max Distance"))


class AmbienceMixer:
    """voices(eye) for a set of Ambience nodes. height_fn(x, y) -> ground z in the BeamNG frame (optional)."""

    def __init__(self, entities, size, height_fn=None):
        self.size = float(size)
        self.sources = [_Source(e, self.size) for e in entities if getattr(e, "ambience", None) is not None]
        self.height_fn = height_fn

    def _ground(self, x, y, default):
        if self.height_fn is None:
            return default
        try:
            z = float(self.height_fn(x, y))
        except Exception:
            return default
        return z if np.isfinite(z) else default

    def voices(self, eye):
        x, y, z = (float(v) for v in eye)
        ground = self._ground(x, y, z - 2.0)
        alt = z - ground
        lo, hi = ALTITUDE_FADE
        altitude = 1.0 - (1.0 - ALTITUDE_FLOOR) * float(np.clip((alt - lo) / (hi - lo), 0.0, 1.0))
        out = []
        beds = {}
        for si, src in enumerate(self.sources):
            # Zone beds: weights by distance to each class's zones, normalised (equal power)
            weights = {}
            for cls, rects in src.zones.items():
                d = float(_rect_distance(rects, x, y).min())
                w = max(0.0, 1.0 - d / BED_FADE)
                if w > 0.0 and src.samples.get(cls):
                    weights[cls] = w
            total = sum(weights.values())
            for cls, w in weights.items():
                sample = src.samples[cls]
                beds[sample] = beds.get(sample, 0.0) + w / total
            # Wind in the trees
            if src.forest is not None and src.wind_sample:
                out.append(self._wind(f"wind:{si}", src, x, y, z, altitude))
            # Nearest river
            if src.rivers and src.river_sample:
                best = None
                p = np.array([x, y, z])
                for pts, loud, widths in src.rivers:
                    d, q, i = _closest_on_polyline(pts, p)
                    if best is None or d < best[0]:
                        best = (d, q, loud, float(widths[i]))
                d, q, loud, width = best
                ref = 10.0 + width
                fade = float(np.clip((RIVER_MAX - d) / (0.25 * RIVER_MAX), 0.0, 1.0))
                gain = RIVER_GAIN * loud * min(1.0, ref / max(d, ref)) * fade
                out.append(Voice(f"river:{si}", src.river_sample, tuple(float(c) for c in q), gain))
            # Nearest shores
            if len(src.shores) and src.shore_sample:
                d = np.linalg.norm(src.shores - np.array([x, y, z]), axis=1)
                order = np.argsort(d)[:SHORE_VOICES]
                for k, j in enumerate(order):
                    dj = float(d[j])
                    if dj >= src.shore_max:
                        gain = 0.0
                    else:
                        ref = max(src.shore_ref, 1.0)
                        fade = float(np.clip((src.shore_max - dj) / (0.25 * src.shore_max), 0.0, 1.0))
                        gain = SHORE_GAIN * min(1.0, ref / max(dj, ref)) ** 0.7 * fade
                    out.append(Voice(f"shore:{si}:{k}", src.shore_sample, tuple(float(c) for c in src.shores[j]),
                                     gain))
        n_nodes = max(1, len(self.sources))
        for sample, share in beds.items():
            out.append(Voice(f"bed:{sample}", sample, None,
                             BED_GAIN * altitude * float(np.sqrt(min(share / n_nodes, 1.0)))))
        return out

    def _wind(self, key, src, x, y, z, altitude):
        grid = src.forest
        g = grid.shape[0]
        r = int(np.ceil(WIND_RADIUS / FOREST_GRID_CELL))
        c0, r0 = int(x // FOREST_GRID_CELL), int(y // FOREST_GRID_CELL)
        rs, cs = slice(max(r0 - r, 0), min(r0 + r + 1, g)), slice(max(c0 - r, 0), min(c0 + r + 1, g))
        block = grid[rs, cs]
        if block.size == 0 or not block.any():
            return Voice(key, src.wind_sample, (x, y, z), 0.0)
        rows = (np.arange(rs.start, rs.stop) + 0.5) * FOREST_GRID_CELL
        cols = (np.arange(cs.start, cs.stop) + 0.5) * FOREST_GRID_CELL
        cc, rr = np.meshgrid(cols, rows)
        d = np.hypot(cc - x, rr - y)
        w = block * np.clip(1.0 - d / WIND_RADIUS, 0.0, 1.0)
        total = float(w.sum())
        if total <= 0.0:
            return Voice(key, src.wind_sample, (x, y, z), 0.0)
        cx, cy = float((w * cc).sum() / total), float((w * rr).sum() / total)
        cz = self._ground(cx, cy, z) + 8.0
        gain = WIND_GAIN * altitude * float(np.clip(total / WIND_FULL, 0.0, 1.0)) ** 0.5
        return Voice(key, src.wind_sample, (cx, cy, cz), gain)
