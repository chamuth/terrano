"""
Translate gizmo math shared by the editor (VisPy) and Real (moderngl) views. Qt- and GL-free.

Everything is in the editor's world frame (x east, y up, z north; see TerrainViewport). The arrows are
labelled like the exported level (BeamNG: X east, Y north, Z up), as the Real view shows it:
    X = editor +x, Y = editor +z, Z = editor +y (up; a prop's Height Offset).
Arrows keep a constant length on screen (`screen_length`). An axis drag moves along the closest point
between the axis line and the mouse ray, so it works from any view angle; the centre square moves
freely over the ground (a terrain pick).
"""
import numpy as np

AXES = {"X": np.array([1.0, 0.0, 0.0]), "Y": np.array([0.0, 0.0, 1.0]), "Z": np.array([0.0, 1.0, 0.0])}
COLORS = {"X": (0.93, 0.30, 0.28, 1.0), "Y": (0.40, 0.85, 0.35, 1.0), "Z": (0.30, 0.56, 1.00, 1.0),
          "C": (0.95, 0.95, 0.95, 1.0)}
HOVER = (1.0, 0.85, 0.2, 1.0)
ARROW_PX = 80.0          # arrow length on screen
PICK_PX = 9.0            # how close the cursor must be to an arrow
CENTRE_PX = 9.0          # half size of the free-move square


def screen_length(project, origin, px=ARROW_PX):
    """World length that spans about `px` pixels at `origin`. project(points (n, 3)) -> (n, 2) pixels
    (NaN behind the camera)."""
    o = np.asarray(origin, np.float64)
    pts = np.vstack([o] + [o + d for d in AXES.values()])
    s = np.asarray(project(pts), np.float64)
    if not np.all(np.isfinite(s[0])):
        return None
    per_m = [np.hypot(*(s[k] - s[0])) for k in range(1, 4) if np.all(np.isfinite(s[k]))]
    per_m = max(per_m) if per_m else 0.0
    return px / per_m if per_m > 1e-9 else None


def tips(origin, length):
    o = np.asarray(origin, np.float64)
    return {a: o + d * length for a, d in AXES.items()}


def _seg_dist(p, a, b):
    ab = b - a
    t = np.clip(np.dot(p - a, ab) / max(np.dot(ab, ab), 1e-12), 0.0, 1.0)
    return float(np.hypot(*(p - (a + t * ab))))


def pick(cursor, project, origin, length, tol=PICK_PX, centre=CENTRE_PX):
    """The gizmo part under the cursor (pixels): "X" / "Y" / "Z", "C" (centre square) or None."""
    if length is None:
        return None
    t = tips(origin, length)
    names = list(t)
    s = np.asarray(project(np.vstack([np.asarray(origin, np.float64)] + [t[a] for a in names])), np.float64)
    if not np.all(np.isfinite(s[0])):
        return None
    c = np.asarray(cursor, np.float64)
    if np.all(np.abs(c - s[0]) <= centre):
        return "C"
    best, best_d = None, tol
    for k, a in enumerate(names, start=1):
        if not np.all(np.isfinite(s[k])):
            continue
        d = _seg_dist(c, s[0], s[k])
        if d <= best_d:
            best, best_d = a, d
    return best


def closest_param(line_o, line_d, ray_o, ray_d):
    """Parameter t of the point on the line line_o + t line_d (unit) closest to the ray; None if parallel."""
    d = np.asarray(line_d, np.float64)
    r = np.asarray(ray_d, np.float64)
    r = r / max(np.linalg.norm(r), 1e-12)
    w0 = np.asarray(line_o, np.float64) - np.asarray(ray_o, np.float64)
    b, dw, rw = float(d @ r), float(d @ w0), float(r @ w0)
    denom = 1.0 - b * b
    if abs(denom) < 1e-6:
        return None
    return (b * rw - dw) / denom


class AxisDrag:
    """One drag along an axis: offset(ray) -> how far (m) the object moved along it since the press."""

    def __init__(self, axis, origin, ray_o, ray_d):
        self.axis = axis
        self.origin = np.asarray(origin, np.float64)
        self.dir = AXES[axis]
        self.t0 = closest_param(self.origin, self.dir, ray_o, ray_d)
        self.last = 0.0

    def offset(self, ray_o, ray_d, limit=None):
        if self.t0 is None:
            return self.last
        t = closest_param(self.origin, self.dir, ray_o, ray_d)
        if t is None:
            return self.last
        d = t - self.t0
        if limit is not None:
            d = float(np.clip(d, -limit, limit))   # rays nearly along the axis jump far: keep it sane
        self.last = d
        return d


def arrow_triangles(project, origin, length, hover=None, width=3.0, head=11.0):
    """
    2D triangles (pixels) and colours drawing the gizmo for views without line widths (the Real view):
    a shaft quad and a head per arrow, and the centre square. Returns (xy (n, 2), rgba (n, 4)).
    """
    t = tips(origin, length)
    names = list(t)
    s = np.asarray(project(np.vstack([np.asarray(origin, np.float64)] + [t[a] for a in names])), np.float64)
    xy, col = [], []
    if not np.all(np.isfinite(s[0])):
        return np.zeros((0, 2), np.float32), np.zeros((0, 4), np.float32)
    o = s[0]

    def add(tris, rgba):
        xy.extend(tris)
        col.extend([rgba] * len(tris))

    for k, a in enumerate(names, start=1):
        if not np.all(np.isfinite(s[k])):
            continue
        tip = s[k]
        v = tip - o
        n = np.hypot(*v)
        if n < 1.0:
            continue
        u = v / n
        p = np.array([-u[1], u[0]])
        rgba = HOVER if hover == a else COLORS[a]
        base = tip - u * head
        w = width / 2.0
        add([o + p * w, base + p * w, base - p * w, o + p * w, base - p * w, o - p * w], rgba)
        add([tip, base + p * head * 0.45, base - p * head * 0.45], rgba)
    c = CENTRE_PX * 0.7
    rgba = HOVER if hover == "C" else COLORS["C"]
    sq = [o + np.array(v) for v in ((-c, -c), (c, -c), (c, c), (-c, -c), (c, c), (-c, c))]
    add(sq, rgba)
    return np.asarray(xy, np.float32), np.asarray(col, np.float32)
