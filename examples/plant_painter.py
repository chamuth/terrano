"""
A small software renderer for leaf, flower, fruit and frond atlases (used by the Sri Lankan trees example).

Sprays are built in 3D at real size (metres): leaf blades are curved grids with a midrib, droop, cupping
and a shape profile; stems are tubes; flowers are petals around an axis; buds and stamens are blobs.
They are rasterised orthographically (x right, z up, the camera looking along +y) with a depth buffer
into a G-buffer (depth, surface id, position on the blade, normal), then shaded per pixel:

    albedo  per-surface colours from base to tip, a lighter midrib, secondary veins, darker margins,
            fine grain, a few blemishes
    light   soft ambient occlusion from the depth buffer (leaves behind others are darker) and a mild
            facing term, as stock atlases bake
    output  colour (bled into the transparent texels), opacity (coverage), normal map (DirectX green)

Everything is deterministic for a seed.
"""
import colorsys
import math

import numpy as np
from PIL import Image
from scipy import ndimage

SS = 2                          # supersampling
Y = np.array([0.0, 1.0, 0.0])
Z = np.array([0.0, 0.0, 1.0])
X = np.array([1.0, 0.0, 0.0])


def unit(v):
    v = np.asarray(v, np.float64)
    return v / max(float(np.linalg.norm(v)), 1e-12)


def rgb(c):
    if isinstance(c, str):
        c = c.lstrip("#")
        return np.array([int(c[i:i + 2], 16) for i in (0, 2, 4)], np.float64) / 255.0
    c = np.asarray(c, np.float64)
    return c / 255.0 if c.max() > 1.0 else c


def vary(c, rng, light=0.1, hue=0.015, sat=0.1):
    r, g, b = rgb(c)
    h, l, s = colorsys.rgb_to_hls(r, g, b)
    h = (h + rng.uniform(-hue, hue)) % 1.0
    l = float(np.clip(l * (1 + rng.uniform(-light, light)), 0, 1))
    s = float(np.clip(s * (1 + rng.uniform(-sat, sat)), 0, 1))
    return np.array(colorsys.hls_to_rgb(h, l, s))


def mix(a, b, t):
    return rgb(a) * (1 - t) + rgb(b) * t


def rot(v, axis, ang):
    """Rodrigues rotation of v around axis."""
    axis = unit(axis)
    return v * math.cos(ang) + np.cross(axis, v) * math.sin(ang) + axis * np.dot(axis, v) * (1 - math.cos(ang))


# ---------------------------------------------------------------------------------------------
# Leaf shape profiles: half-width (0..1) at t along the blade
# ---------------------------------------------------------------------------------------------

def profile(shape, t):
    t = np.asarray(t, np.float64)
    if shape == "lance":            # narrow, widest below the middle, long point (mango, na)
        return np.sin(np.pi * np.clip(t, 0, 1) ** 0.7) ** 0.8
    if shape == "linear":           # very narrow, parallel sides (na, asoka leaflets)
        return np.clip(np.sin(np.pi * t) ** 0.45, 0, 1) * (1 - 0.35 * t)
    if shape == "ovate":
        return np.sin(np.pi * np.clip(t, 0, 1) ** 0.6) ** 0.65
    if shape == "elliptic":
        return np.sin(np.pi * t) ** 0.6
    if shape == "obovate":
        return np.sin(np.pi * np.clip(t, 0, 1) ** 1.5) ** 0.6
    if shape == "oblong":           # round ends, parallel sides (rain tree leaflets)
        return np.sin(np.pi * t) ** 0.3
    if shape == "rhomboid":         # rain tree: asymmetric diamond-ish leaflet
        return np.sin(np.pi * np.clip(t, 0, 1) ** 0.9) ** 0.7
    if shape == "falcate":          # neem: sickle-shaped, toothed
        return np.sin(np.pi * np.clip(t, 0, 1) ** 0.8) ** 0.9
    if shape == "petal":            # rounded petal with a narrow claw
        return np.sin(np.pi * np.clip(t, 0, 1) ** 1.25) ** 0.45
    if shape == "round":
        return np.sqrt(np.clip(1 - (2 * t - 1) ** 2, 0, 1))
    return np.sin(np.pi * t) ** 0.6


# ---------------------------------------------------------------------------------------------
# Scene
# ---------------------------------------------------------------------------------------------

class Material:
    """Per-surface shading parameters."""

    def __init__(self, base, tip=None, rib=None, veins=0, vein_slant=0.9, vein_strength=0.1, rib_width=0.06,
                 margin=0.18, kind="leaf", spot=0.0, sheen=0.0, edge_color=None, gradient=0.25, center=None,
                 center_size=0.0):
        self.base = rgb(base)
        self.tip = rgb(tip) if tip is not None else self.base
        self.rib = rgb(rib) if rib is not None else np.clip(self.base * 1.25 + 0.05, 0, 1)
        self.veins = veins
        self.vein_slant = vein_slant
        self.vein_strength = vein_strength
        self.rib_width = rib_width
        self.margin = margin
        self.kind = kind            # leaf | petal | stem | blob
        self.spot = spot
        self.sheen = sheen
        self.edge = rgb(edge_color) if edge_color is not None else None
        self.gradient = gradient
        self.center = rgb(center) if center is not None else None
        self.center_size = center_size


class Scene:
    """Triangles with per-vertex (t, s) and normals, each tagged with a surface (Material) id."""

    def __init__(self, seed=0):
        self.rng = np.random.default_rng(seed)
        self.tri_p, self.tri_n, self.tri_ts, self.tri_id = [], [], [], []
        self.materials = []

    def material(self, m):
        self.materials.append(m)
        return len(self.materials) - 1

    def grid(self, pos, nrm, t, s, mid):
        """A (rows, cols) grid surface; t (rows,) along, s (cols,) across."""
        r, c = pos.shape[:2]
        i = np.arange(r - 1)[:, None]
        j = np.arange(c - 1)[None, :]
        a = (i * c + j).ravel()
        b = a + c
        faces = np.concatenate([np.stack([a, a + 1, b + 1], -1), np.stack([a, b + 1, b], -1)])
        P = pos.reshape(-1, 3)
        N = nrm.reshape(-1, 3)
        TS = np.stack(np.broadcast_arrays(t[:, None], s[None, :]), -1).reshape(-1, 2)
        self.tri_p.append(P[faces])
        self.tri_n.append(N[faces])
        self.tri_ts.append(TS[faces])
        self.tri_id.append(np.full(len(faces), mid, np.int32))

    # -- primitives (metres) --
    def leaf(self, base, direction, normal, length, width, shape, mat, droop=0.0, curl=0.0, cup=0.15,
             twist=0.0, rows=12, cols=5, serrate=0, asym=0.0, petiole=0.0, stem_mat=None, lobes=0.0):
        """A leaf blade from `base` along `direction`, its face towards `normal`."""
        D = unit(direction)
        N = unit(np.asarray(normal, np.float64) - D * np.dot(normal, D))
        if petiole > 0:
            end = base + D * petiole
            self.stem([base, end], max(width * 0.035, 0.0012), stem_mat if stem_mat is not None else mat)
            base = end
        side = unit(np.cross(N, D))
        t = np.linspace(0, 1, rows)
        s = np.linspace(-1, 1, cols)
        # Midrib: bends down with droop, sideways with curl
        pts = [np.asarray(base, np.float64)]
        dirs = []
        d = D.copy()
        step = length / (rows - 1)
        for k in range(rows):
            tt = t[k]
            dk = unit(D - Z * droop * tt * 1.5 + side * curl * tt)
            dirs.append(dk)
            if k:
                pts.append(pts[-1] + dk * step)
        pts = np.array(pts)
        dirs = np.array(dirs)
        w = profile(shape, t) * width * 0.5
        if serrate:
            w = w * (1.0 - 0.18 * ((t * serrate) % 1.0) * (t > 0.08))
        if lobes:
            # Deep pinnate lobes (breadfruit): sinuses cut most of the way to the midrib
            k = np.clip((t - 0.12) / 0.88, 0, 1)
            cut = 0.14 + 0.86 * np.abs(np.cos(np.pi * lobes * k)) ** 1.1
            w = w * np.where(t < 0.12, 1.0, cut) * (1.0 + 0.35 * (t > 0.12))
        sides = np.array([unit(np.cross(N, dd)) for dd in dirs])
        norms = np.array([unit(np.cross(dd, sd)) for dd, sd in zip(dirs, sides)])
        if twist:
            for k in range(rows):
                a = twist * t[k]
                sides[k] = rot(sides[k], dirs[k], a)
                norms[k] = rot(norms[k], dirs[k], a)
        wl = w[:, None] * (1.0 + asym * np.sign(s))[None, :]
        pos = (pts[:, None, :] + sides[:, None, :] * (wl * s[None, :])[..., None]
               + norms[:, None, :] * (cup * wl * s[None, :] ** 2)[..., None])
        # Normals: tilt towards the cup
        nrm = norms[:, None, :] - sides[:, None, :] * (2 * cup * s[None, :])[..., None]
        nrm = nrm / np.linalg.norm(nrm, axis=-1, keepdims=True)
        self.grid(pos, nrm, t, s, mat)
        return pts[-1]

    def stem(self, points, radius, mat, radius_end=None, sides=None):
        """A tube along points, drawn as a ribbon facing the camera (with round-tube normals)."""
        P = np.asarray(points, np.float64)
        if len(P) < 2:
            return
        n = len(P)
        tng = np.gradient(P, axis=0)
        tng /= np.maximum(np.linalg.norm(tng, axis=1, keepdims=True), 1e-12)
        off = np.cross(tng, Y)
        bad = np.linalg.norm(off, axis=1) < 1e-6
        off[bad] = X
        off /= np.linalg.norm(off, axis=1, keepdims=True)
        r = np.linspace(radius, radius if radius_end is None else radius_end, n)
        s = np.linspace(-1, 1, 3)
        pos = P[:, None, :] + off[:, None, :] * (r[:, None] * s[None, :])[..., None]
        nrm = off[:, None, :] * s[None, :, None] - Y[None, None, :] * np.sqrt(1 - s ** 2)[None, :, None] * 1.0
        nrm = nrm / np.maximum(np.linalg.norm(nrm, axis=-1, keepdims=True), 1e-9)
        self.grid(pos, nrm, np.linspace(0, 1, n), s, mat)

    def blob(self, center, radius, mat, squash=1.0, segs=8):
        """A sphere seen from the front: a disc facing the camera with sphere normals."""
        a = np.linspace(0, 2 * np.pi, segs + 1)
        rr = np.linspace(0, 1, 4)
        pos = np.zeros((4, segs + 1, 3))
        nrm = np.zeros((4, segs + 1, 3))
        for i, q in enumerate(rr):
            x = np.cos(a) * q
            z = np.sin(a) * q * squash
            pos[i] = np.column_stack([x, np.zeros_like(x), z]) * radius + center
            nz = np.sqrt(np.clip(1 - q * q, 0, 1))
            nrm[i] = np.column_stack([np.cos(a) * q, -np.full_like(x, nz), np.sin(a) * q])
        # Bulge towards the camera so depth sorting against neighbours works
        pos[:, :, 1] -= radius * np.sqrt(np.clip(1 - rr ** 2, 0, 1))[:, None]
        self.grid(pos, nrm, rr, np.linspace(-1, 1, segs + 1), mat)

    def flower(self, center, axis, n_petals, petal_len, petal_w, mat, cup=0.6, center_mat=None, center_r=0.0,
               roll=0.0, droop=0.15, shape="petal"):
        """Petals around `axis` (towards the viewer-ish), opening `cup` (0 flat .. 1 closed)."""
        A = unit(axis)
        e1 = unit(np.cross(A, Z if abs(A[2]) < 0.9 else X))
        e2 = np.cross(A, e1)
        for k in range(n_petals):
            ang = roll + 2 * np.pi * k / n_petals + self.rng.normal(0, 0.08)
            radial = e1 * math.cos(ang) + e2 * math.sin(ang)
            d = unit(radial * (1 - cup) + A * cup)
            self.leaf(center, d, A - radial * 0.3, petal_len * self.rng.uniform(0.9, 1.08), petal_w, shape, mat,
                      droop=droop * self.rng.uniform(0.5, 1.2), cup=0.25, rows=6, cols=5)
        if center_mat is not None and center_r > 0:
            self.blob(center - Y * petal_len * 0.1, center_r, center_mat)

    # -- rendering --
    def render(self, size, ppm, origin, seed=0, ao=0.35, grain=0.05):
        """Render to (colour RGB, opacity L, normal RGB) PIL images of `size` px (w, h) at `ppm` pixels
        per metre; `origin` = world (x, z) of the image's top-left corner."""
        W, H = size[0] * SS, size[1] * SS
        sc = ppm * SS
        P = np.concatenate(self.tri_p) if self.tri_p else np.zeros((0, 3, 3))
        NN = np.concatenate(self.tri_n) if self.tri_n else np.zeros((0, 3, 3))
        TS = np.concatenate(self.tri_ts) if self.tri_ts else np.zeros((0, 3, 2))
        ID = np.concatenate(self.tri_id) if self.tri_id else np.zeros(0, np.int32)
        sx = (P[..., 0] - origin[0]) * sc
        sy = (origin[1] - P[..., 2]) * sc
        dz = P[..., 1]
        depth = np.full((H, W), np.inf, np.float32)
        gid = np.full((H, W), -1, np.int32)
        gts = np.zeros((H, W, 2), np.float32)
        gn = np.zeros((H, W, 3), np.float32)
        x0 = np.clip(np.floor(sx.min(1)).astype(int), 0, W - 1)
        x1 = np.clip(np.ceil(sx.max(1)).astype(int), 0, W - 1)
        y0 = np.clip(np.floor(sy.min(1)).astype(int), 0, H - 1)
        y1 = np.clip(np.ceil(sy.max(1)).astype(int), 0, H - 1)
        for k in range(len(P)):
            if x1[k] < x0[k] or y1[k] < y0[k]:
                continue
            ax, bx, cx = sx[k]
            ay, by, cy = sy[k]
            den = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
            if abs(den) < 1e-9:
                continue
            xs = np.arange(x0[k], x1[k] + 1) + 0.5
            ys = np.arange(y0[k], y1[k] + 1) + 0.5
            gx, gy = np.meshgrid(xs, ys)
            l0 = ((by - cy) * (gx - cx) + (cx - bx) * (gy - cy)) / den
            l1 = ((cy - ay) * (gx - cx) + (ax - cx) * (gy - cy)) / den
            l2 = 1 - l0 - l1
            inside = (l0 >= -1e-6) & (l1 >= -1e-6) & (l2 >= -1e-6)
            if not inside.any():
                continue
            z = l0 * dz[k, 0] + l1 * dz[k, 1] + l2 * dz[k, 2]
            sub = depth[y0[k]:y1[k] + 1, x0[k]:x1[k] + 1]
            win = inside & (z < sub)
            if not win.any():
                continue
            sub[win] = z[win]
            gid[y0[k]:y1[k] + 1, x0[k]:x1[k] + 1][win] = ID[k]
            for c in range(2):
                v = l0 * TS[k, 0, c] + l1 * TS[k, 1, c] + l2 * TS[k, 2, c]
                gts[y0[k]:y1[k] + 1, x0[k]:x1[k] + 1, c][win] = v[win]
            for c in range(3):
                v = l0 * NN[k, 0, c] + l1 * NN[k, 1, c] + l2 * NN[k, 2, c]
                gn[y0[k]:y1[k] + 1, x0[k]:x1[k] + 1, c][win] = v[win]
        return self._shade(depth, gid, gts, gn, size, seed, ao, grain)

    def _shade(self, depth, gid, gts, gn, size, seed, ao_k, grain):
        rng = np.random.default_rng(seed)
        H, W = gid.shape
        cov = gid >= 0
        t, s = gts[..., 0], gts[..., 1]
        a_s = np.abs(s)
        col = np.zeros((H, W, 3), np.float64)
        n_mat = len(self.materials)
        base = np.array([m.base for m in self.materials] or [[0, 0, 0]])
        tip = np.array([m.tip for m in self.materials] or [[0, 0, 0]])
        rib = np.array([m.rib for m in self.materials] or [[0, 0, 0]])
        idx = np.where(cov, gid, 0)
        grad = np.array([m.gradient for m in self.materials] or [0.0])[idx]
        col = base[idx] * (1 - (t ** 1.3 * grad)[..., None]) + tip[idx] * (t ** 1.3 * grad)[..., None]
        kinds = np.array([m.kind for m in self.materials] or ["leaf"])
        kind = kinds[idx]
        leafy = (kind == "leaf")
        # Midrib and secondary veins
        rw = np.array([m.rib_width for m in self.materials] or [0.05])[idx]
        ribv = np.exp(-(s / np.maximum(rw, 1e-3)) ** 2) * (t < 0.97)
        col = np.where(leafy[..., None], col * (1 - ribv[..., None] * 0.6) + rib[idx] * ribv[..., None] * 0.6, col)
        nv = np.array([m.veins for m in self.materials] or [0])[idx]
        slant = np.array([m.vein_slant for m in self.materials] or [0.9])[idx]
        vs = np.array([m.vein_strength for m in self.materials] or [0.0])[idx]
        f = (t * nv - a_s * slant) % 1.0
        line = np.clip(1 - np.minimum(f, 1 - f) / 0.07, 0, 1) * (a_s > 0.06) * (a_s < 0.9) * (t > 0.05) * (nv > 0)
        col = col * (1 + (line * vs)[..., None])
        # Margins darker (leaves) / petal edge colour
        mg = np.array([m.margin for m in self.materials] or [0.0])[idx]
        col = col * (1 - (mg * a_s ** 5)[..., None])
        for i, m in enumerate(self.materials):
            if m.edge is None and m.center is None and m.kind != "stem":
                continue
            sel = cov & (gid == i)
            if not sel.any():
                continue
            if m.edge is not None:
                e = np.clip((a_s[sel] - 0.55) / 0.45, 0, 1) ** 1.5 * np.clip(t[sel] * 1.6, 0, 1)
                col[sel] = col[sel] * (1 - e[:, None]) + m.edge * e[:, None]
            if m.center is not None and m.center_size > 0:
                e = np.clip(1 - t[sel] / m.center_size, 0, 1) ** 1.2
                col[sel] = col[sel] * (1 - e[:, None]) + m.center * e[:, None]
            if m.kind == "stem":
                col[sel] *= (0.8 + 0.2 * (1 - a_s[sel] ** 2))[:, None]
        # Blemishes: a few darker / yellowed spots on the blades
        spots = np.zeros((H, W))
        n_sp = int(W * H / 25000)
        if n_sp:
            ys, xs = rng.integers(0, H, n_sp), rng.integers(0, W, n_sp)
            spots[ys, xs] = rng.uniform(0.5, 1.0, n_sp)
            spots = ndimage.gaussian_filter(spots, 1.2 * SS) * 25
        spot_k = np.array([m.spot for m in self.materials] or [0.0])[idx]
        col = col * (1 - np.clip(spots * spot_k, 0, 0.5))[..., None] + \
            np.array([0.45, 0.38, 0.12]) * np.clip(spots * spot_k, 0, 0.5)[..., None] * 0.5
        # Grain
        g = ndimage.gaussian_filter(rng.normal(0, 1, (H, W)), 0.7 * SS)
        g2 = ndimage.gaussian_filter(rng.normal(0, 1, (H, W)), 3.0 * SS)
        g = g / max(float(g.std()), 1e-6) * 0.6 + g2 / max(float(g2.std()), 1e-6) * 0.4
        col = col * (1 + grain * g)[..., None]
        # View-space normal (x right, y up, z towards the viewer), two-sided
        nv3 = np.stack([gn[..., 0], gn[..., 2], -gn[..., 1]], -1)
        back = nv3[..., 2] < 0
        nv3[back] *= -1
        nv3 /= np.maximum(np.linalg.norm(nv3, axis=-1, keepdims=True), 1e-6)
        # Lighting baked lightly: facing term and sheen
        sheen = np.array([m.sheen for m in self.materials] or [0.0])[idx]
        L = unit([0.35, 0.6, 0.7])
        lam = np.clip(nv3 @ L, 0, 1)
        col = col * (0.82 + 0.18 * nv3[..., 2])[..., None] + (sheen * lam ** 8)[..., None] * 0.35
        # Ambient occlusion from the depth buffer: darker where the surface is behind its neighbours
        if ao_k > 0 and cov.any():
            dfill = np.where(cov, depth, 0.0)
            r = 6 * SS
            w = ndimage.gaussian_filter(cov.astype(np.float64), r)
            mean = ndimage.gaussian_filter(dfill, r) / np.maximum(w, 1e-6)
            behind = np.clip((np.where(cov, depth, mean) - mean) / 0.03, 0, 1)
            near_mask = ndimage.gaussian_filter(cov.astype(np.float64), 2 * SS)
            occ = np.clip(behind * near_mask, 0, 1)
            col = col * (1 - ao_k * occ)[..., None]
        # Downsample: coverage-weighted colour, coverage as opacity
        cov_f = cov.astype(np.float64)

        def down(a):
            if a.ndim == 2:
                return a.reshape(size[1], SS, size[0], SS).mean(axis=(1, 3))
            return a.reshape(size[1], SS, size[0], SS, a.shape[-1]).mean(axis=(1, 3))
        alpha = down(cov_f)
        c = down(col * cov_f[..., None]) / np.maximum(alpha, 1e-6)[..., None]
        nn = down(nv3 * cov_f[..., None]) / np.maximum(alpha, 1e-6)[..., None]
        nn[alpha <= 0] = (0, 0, 1)
        nn /= np.maximum(np.linalg.norm(nn, axis=-1, keepdims=True), 1e-6)
        return finish(c, alpha, nn)


def finish(col, alpha, normal):
    """PIL images from linear arrays: colour bled into transparent texels, opacity, DirectX normal map."""
    col = np.clip(col, 0, 1)
    solid = alpha > 0.5
    if solid.any():
        _, (iy, ix) = ndimage.distance_transform_edt(~solid, return_indices=True)
        bled = col[iy, ix]
        bled = ndimage.gaussian_filter(bled, (4, 4, 0))
        col = np.where(solid[..., None], col, bled)
    color = Image.fromarray((col * 255 + 0.5).astype(np.uint8), "RGB")
    opacity = Image.fromarray((np.clip(alpha, 0, 1) * 255 + 0.5).astype(np.uint8), "L")
    nm = np.stack([normal[..., 0] * 0.5 + 0.5, -normal[..., 1] * 0.5 + 0.5, normal[..., 2] * 0.5 + 0.5], -1)
    normal_img = Image.fromarray((np.clip(nm, 0, 1) * 255 + 0.5).astype(np.uint8), "RGB")
    return color, opacity, normal_img


# ---------------------------------------------------------------------------------------------
# Atlases
# ---------------------------------------------------------------------------------------------

def atlas(builders, cols, rows, cell_m, px=1024, seed=0, ao=0.35, grain=0.05, height_px=None):
    """Render sprays into a cols x rows grid. builders: [fn(scene, base (x, y, z) at the cell's bottom
    centre, cell size m, index)]; cells are `cell_m` metres wide. Returns ((colour, opacity, normal),
    metres per pixel)."""
    hpx = height_px or px
    cw_px, ch_px = px / cols, hpx / rows
    ppm = cw_px / cell_m
    sc = Scene(seed)
    for i in range(cols * rows):
        c, r = i % cols, i // cols
        x = (c + 0.5) * cw_px / ppm
        z = -((r + 1) * ch_px - 0.03 * ch_px) / ppm
        builders[i % len(builders)](sc, np.array([x, 0.0, z]), (cw_px / ppm, ch_px / ppm), i)
    return sc.render((px, hpx), ppm, (0.0, 0.0), seed, ao, grain), 1.0 / ppm


def card_lengths(cards, mpp, size):
    """Real lengths (m) of measured cards in an atlas of `size` (w, h) px at mpp metres per pixel."""
    out = []
    for cd in cards:
        q = np.array(cd["quad"], np.float64) * np.array(size, np.float64)
        out.append(float(np.linalg.norm(q[3] - q[0])) * mpp)
    return out


# ---------------------------------------------------------------------------------------------
# Bark and fruit textures (tiling, u around, v along)
# ---------------------------------------------------------------------------------------------

def _noise(shape, sigma, rng, wrap=True):
    n = ndimage.gaussian_filter(rng.normal(0, 1, shape), sigma, mode="wrap" if wrap else "reflect")
    return n / max(float(n.std()), 1e-9)


def _maps_from_height(col, h, strength=4.0):
    gy, gx = np.gradient(ndimage.gaussian_filter(h, 0.8, mode="wrap"))
    n = np.dstack([-gx * strength, gy * strength, np.ones_like(h)])
    n /= np.linalg.norm(n, axis=2, keepdims=True)
    color = Image.fromarray((np.clip(col, 0, 1) * 255 + 0.5).astype(np.uint8), "RGB")
    nm = np.stack([n[..., 0] * 0.5 + 0.5, -n[..., 1] * 0.5 + 0.5, n[..., 2] * 0.5 + 0.5], -1)
    normal = Image.fromarray((np.clip(nm, 0, 1) * 255 + 0.5).astype(np.uint8), "RGB")
    return color, normal


def palm_bark(base, scar, rings, size=(512, 1024), seed=1, fibre=0.08, crack=0.25, lichen=None, ring_w=0.06,
              band=None):
    """Palm trunk bark tiling vertically: leaf-scar rings, vertical fibres and cracks, blotches.
    size = (around, along) px; one texture repeat covers `rings` rings."""
    rng = np.random.default_rng(seed)
    w, h = size
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float64)
    fib = _noise((h, w), (10, 0.7), rng)
    fib2 = _noise((h, w), (40, 2.0), rng)
    blot = _noise((h, w), 30, rng)
    wob = 0.012 * np.sin(2 * np.pi * xx / w * 3 + rng.uniform(0, 6)) + 0.006 * _noise((h, w), 20, rng)
    rp = (yy / h * rings + wob) % 1.0
    ring = np.exp(-((rp - 0.5) / ring_w) ** 2)
    ring_edge = np.exp(-((rp - 0.5 - ring_w * 1.4) / (ring_w * 0.6)) ** 2)
    cr = np.clip(np.abs(_noise((h, w), (25, 1.0), rng)) - (2.2 - crack * 2), 0, 1)
    c0 = rgb(base)
    col = c0[None, None, :] * (1 + 0.07 * fib[..., None] + 0.05 * fib2[..., None] + 0.08 * blot[..., None])
    col = col * (1 - ring[..., None] * 0.55) + rgb(scar)[None, None, :] * ring[..., None] * 0.55
    col = col * (1 + 0.12 * ring_edge[..., None])
    col = col * (1 - cr[..., None] * 0.5)
    if band is not None:
        col = col * (1 - ring[..., None] * 0.6) + rgb(band) * ring[..., None] * 0.6
    if lichen is not None:
        lm = np.clip(_noise((h, w), 14, rng) - 1.2, 0, 1) * 0.7
        col = col * (1 - lm[..., None]) + rgb(lichen) * lm[..., None]
    hgt = 0.5 + fibre * fib - 0.3 * ring + 0.1 * ring_edge - 0.3 * cr
    return _maps_from_height(col, hgt, 5.0)


def smooth_bark(base, streak, size=(512, 512), seed=1):
    """Smooth green crownshaft / young stem: faint vertical streaks."""
    rng = np.random.default_rng(seed)
    w, h = size
    st = _noise((h, w), (60, 1.2), rng)
    bl = _noise((h, w), 40, rng)
    col = rgb(base)[None, None, :] * (1 + 0.05 * bl[..., None]) * (1 - 0.06 * st[..., None]) + \
        rgb(streak) * np.clip(st, 0, 3)[..., None] * 0.04
    return _maps_from_height(col, 0.5 + 0.03 * st, 2.0)


def fruit_texture(kind, size=256, seed=1):
    """Fruit skins (u around, v along: image top = the stalk end)."""
    rng = np.random.default_rng(seed)
    h = w = size
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float64)
    t = yy / h                       # 0 at the stalk .. 1 at the far end
    u = xx / w
    if kind == "coconut":
        rib = np.abs(np.sin(np.pi * u * 3)) ** 6
        col = mix("#6f8a22", "#9aa02c", t)[..., :] if False else (
            rgb("#6c8a20")[None, None] * (1 - t[..., None] * 0.2) + rgb("#a8a030")[None, None] * t[..., None] * 0.2)
        col = col * (1 + 0.06 * _noise((h, w), 6, rng)[..., None]) * (1 - 0.08 * rib[..., None])
        cap = np.clip(1 - t / 0.12, 0, 1) ** 1.5
        col = col * (1 - cap[..., None]) + rgb("#6a4a28") * cap[..., None]
        tip = np.clip((t - 0.93) / 0.07, 0, 1)
        col = col * (1 - tip[..., None] * 0.5) + rgb("#5a4a2a") * tip[..., None] * 0.5
        hgt = 0.5 - 0.15 * rib + 0.05 * _noise((h, w), 3, rng)
    elif kind == "areca":
        col = rgb("#d86a18")[None, None] * (1 + 0.08 * _noise((h, w), 8, rng)[..., None])
        col = col * (1 - (np.clip(1 - t / 0.15, 0, 1))[..., None] * 0.5) + \
            rgb("#7a8a28") * (np.clip(1 - t / 0.15, 0, 1))[..., None] * 0.5
        hgt = 0.5 + 0.03 * _noise((h, w), 3, rng)
    elif kind == "mango":
        blush = np.clip(np.cos(2 * np.pi * (u - 0.25)) * 0.8 + 0.2 * _noise((h, w), 16, rng), 0, 1) * (1 - t * 0.5)
        col = mix("#7a9a2a", "#b0a830", 0.3) * (1 + 0.05 * _noise((h, w), 10, rng)[..., None])
        col = col * (1 - blush[..., None] * 0.5) + rgb("#b8402a") * blush[..., None] * 0.5
        dots = (rng.uniform(size=(h, w)) > 0.995).astype(float)
        col = col * (1 + ndimage.gaussian_filter(dots, 0.8)[..., None] * 3)
        hgt = 0.5 + 0.02 * _noise((h, w), 3, rng)
    elif kind == "breadfruit":
        pts = rng.uniform(0, 1, (220, 2)) * [w, h]
        from scipy.spatial import cKDTree
        tree = cKDTree(np.vstack([pts + [dx * w, dy * h] for dx in (-1, 0, 1) for dy in (-1, 0, 1)]))
        dd, _ = tree.query(np.column_stack([xx.ravel(), yy.ravel()]), k=2)
        cell = (dd[:, 1] - dd[:, 0]).reshape(h, w)
        edge = np.exp(-cell / 1.6)
        col = rgb("#86a032")[None, None] * (1 + 0.08 * _noise((h, w), 12, rng)[..., None])
        col = col * (1 - edge[..., None] * 0.35) + rgb("#c8b050") * (edge[..., None] * 0.15)
        hgt = 0.5 + 0.3 * np.clip(cell / 6, 0, 1)
    elif kind == "cassia_pod":
        seg = np.abs(np.sin(np.pi * t * 22)) ** 30
        col = rgb("#2e2218")[None, None] * (1 + 0.15 * _noise((h, w), (2, 10), rng)[..., None])
        col = col * (1 + seg[..., None] * 0.4)
        hgt = 0.5 + 0.2 * seg
    elif kind == "flat_pod":
        col = rgb("#9a3c1c")[None, None] * (1 + 0.1 * _noise((h, w), 10, rng)[..., None])
        seam = np.exp(-((u - 0.5) / 0.02) ** 2) + np.exp(-(u / 0.02) ** 2)
        col = col * (1 - seam[..., None] * 0.3)
        hgt = 0.5 - 0.1 * seam
    elif kind == "wood_apple":       # Limonia: a hard woody shell, grey-brown with pale scurfy speckles
        col = rgb("#7a6e58")[None, None] * (1 + 0.1 * _noise((h, w), 10, rng)[..., None])
        scurf = np.clip(_noise((h, w), 1.2, rng) - 1.2, 0, None)
        col = col * (1 - scurf[..., None] * 0.25) + rgb("#c8c0a8") * scurf[..., None] * 0.25
        cap = np.clip(1 - t / 0.08, 0, 1)
        col = col * (1 - cap[..., None] * 0.4) + rgb("#4a3e2a") * cap[..., None] * 0.4
        hgt = 0.5 + 0.04 * _noise((h, w), 2, rng) - 0.05 * scurf
    else:
        col = rgb("#7a9a2a")[None, None] * np.ones((h, w, 1))
        hgt = np.full((h, w), 0.5)
    return _maps_from_height(col, hgt, 3.0)


def save(images, folder, stem_name):
    """Write (colour, opacity, normal) or (colour, normal) PNGs; returns {map key: path}."""
    import os
    os.makedirs(folder, exist_ok=True)
    keys = ("baseColorMap", "opacityMap", "normalMap") if len(images) == 3 else ("baseColorMap", "normalMap")
    out = {}
    for key, img in zip(keys, images):
        p = os.path.join(folder, f"{stem_name}_{key}.png")
        img.save(p, optimize=True)
        out[key] = p
    return out
