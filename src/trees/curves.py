"""
Curves for tree properties (SpeedTree's "volume control"): a property's value is its base value times a
curve, read either by where a node sits on its parent ("parent" curves, x = 0 at the generator's First
boundary .. 1 at its Last) or along the node itself ("profile" curves, x = 0 at its base .. 1 at its tip).

A curve is a list of [x, y] points (x in 0..1, sorted, y usually 0..1), evaluated as a monotone cubic
(Fritsch-Carlson), so it never overshoots between points and editing one point never ripples far.
"""
import numpy as np

PRESETS = {
    "Flat": [[0.0, 1.0], [1.0, 1.0]],
    "Rising": [[0.0, 0.0], [1.0, 1.0]],
    "Falling": [[0.0, 1.0], [1.0, 0.0]],
    "Bell": [[0.0, 0.1], [0.5, 1.0], [1.0, 0.1]],
    "Ease In": [[0.0, 0.0], [0.6, 0.25], [1.0, 1.0]],
    "Ease Out": [[0.0, 0.0], [0.4, 0.75], [1.0, 1.0]],
    "Round": [[0.0, 0.12], [0.15, 0.62], [0.5, 1.0], [0.85, 0.62], [1.0, 0.12]],
    "Cone": [[0.0, 1.0], [1.0, 0.08]],
}


def normalize(points):
    """Sorted [[x, y], ...] with x clipped to 0..1 and at least two points (None -> None = flat)."""
    if not points:
        return None
    pts = sorted(([float(np.clip(p[0], 0.0, 1.0)), float(p[1])] for p in points), key=lambda p: p[0])
    out = []
    for p in pts:
        if out and abs(p[0] - out[-1][0]) < 1e-6:
            out[-1] = p
        else:
            out.append(p)
    if len(out) == 1:
        out = [[0.0, out[0][1]], [1.0, out[0][1]]]
    return out


def is_flat(points):
    pts = normalize(points)
    return pts is None or all(abs(p[1] - 1.0) < 1e-9 for p in pts)


def evaluate(points, x):
    """Curve value(s) at x (scalar or array). Outside the points the end values hold."""
    pts = normalize(points)
    xa = np.asarray(x, np.float64)
    if pts is None:
        return np.ones_like(xa) if xa.ndim else 1.0
    px = np.array([p[0] for p in pts])
    py = np.array([p[1] for p in pts])
    n = len(px)
    h = np.diff(px)
    delta = np.diff(py) / np.maximum(h, 1e-12)
    m = np.zeros(n)
    m[0], m[-1] = delta[0], delta[-1]
    for i in range(1, n - 1):
        if delta[i - 1] * delta[i] <= 0:
            m[i] = 0.0
        else:
            w1, w2 = 2 * h[i] + h[i - 1], h[i] + 2 * h[i - 1]
            m[i] = (w1 + w2) / (w1 / delta[i - 1] + w2 / delta[i])
    xc = np.clip(xa, px[0], px[-1])
    i = np.clip(np.searchsorted(px, xc, side="right") - 1, 0, n - 2)
    t = (xc - px[i]) / np.maximum(h[i], 1e-12)
    t2, t3 = t * t, t * t * t
    y = ((2 * t3 - 3 * t2 + 1) * py[i] + (t3 - 2 * t2 + t) * h[i] * m[i]
         + (-2 * t3 + 3 * t2) * py[i + 1] + (t3 - t2) * h[i] * m[i + 1])
    return float(y) if np.ndim(y) == 0 else y
