"""
Common Sri Lankan trees made with the Tree Editor's engine, for the Sri Lankan Lowlands example.

Species (Sinhala name, after the Dilmah Conservation arboretum list), each a generator graph saved in the
project as `assets/trees/<name>.tree.json`, so it opens in File > Tree Editor like any tree you make.
Dimensions follow the species (heights, trunk, crown spread, leaf and fruit sizes), checked against
reference photos:

    sl_pol        Pol, coconut palm (Cocos nucifera)        18 m; curved ringed trunk, ~30 arching 5 m fronds
                                                             with hanging leaflets, dry fronds, coconut bunches
    sl_puwak      Puwak, areca palm (Areca catechu)         14 m; 15 cm trunk with pale rings, green
                                                             crownshaft, 2 m fronds, orange nut bunches
    sl_na         Na, ironwood (Mesua ferrea)               18 m; straight trunk, dense cone of narrow leaves,
                                                             limp red young leaves, white flowers
    sl_kohomba    Kohomba, neem (Azadirachta indica)        14 m; trunk forking at 4 m, airy crown of
                                                             pinnate leaves with toothed sickle leaflets
    sl_kumbuk     Kumbuk (Terminalia arjuna)                24 m; pale buttressed trunk, drooping boughs
    sl_amba       Amba, mango (Mangifera indica)            14 m; short trunk, 4 big limbs, dense dark dome,
                                                             leaf whorls, bronze young leaves, mangoes
    sl_del        Del, breadfruit (Artocarpus altilis)      16 m; upright crown, 50 cm lobed leaves, fruit
    sl_mara       Pare mara, rain tree (Samanea saman)      18 m high, ~28 m wide; massive short trunk, sinuous
                                                             limbs, bipinnate leaves, pink powder puffs
    sl_ehela      Ehela, golden shower (Cassia fistula)     11 m; hanging yellow racemes, long black pods
    sl_kaha_mara  Yellow-flame tree (Peltophorum)           15 m; forked dark trunk, fine leaves, upright
                                                             yellow panicles, copper pods
    sl_tabebuia   Pink tabebuia (Tabebuia rosea)            15 m; forked, palmate leaves, pink trumpets
    sl_asoka      Asoka (Saraca asoca)                      8 m; dense, drooping leaves, limp pink young
                                                             leaves, orange-red flower heads on the branches

Leaf, flower and frond atlases are rendered from 3D sprays at real size by `plant_painter` (depth, veins,
ambient occlusion, normal maps); fruit skins and palm bark are painted there too. Broadleaf bark reuses
the game's common tree bark textures, tinted per species. Fruits are Fruit generators (lathe meshes).
"""
import math
import os
import shutil
import tempfile

import numpy as np

from src.trees import graph, library, materials

import plant_painter as pp
from plant_painter import Material, X, Y, Z, rot, unit, vary

PALM_WIND = {"windScale": 0.6, "trunkBendScale": 0.1, "branchAmp": 0.08, "detailAmp": 0.25, "detailFreq": 2.5}
STOCK_BARK = {"oak": "oak/t_oak_bark/t_oak_bark", "beech": "beech/t_beech_trunk/t_beech_bark",
              "poplar": "poplar/t_poplar_bark/t_poplar_bark", "birch": "birch/t_birch_bark/t_birch_bark"}
FLAT = [[0, 1], [1, 1]]


# =============================================================================================
# Spray building blocks (metres; the spray stands on `base`, growing up +z, facing the camera -y)
# =============================================================================================

def twig(sc, base, length, mat, rng, lean=0.0, wobble=0.012, r0=0.004, r1=0.0018, n=10, bend=0.0,
         direction=None):
    pts = [np.asarray(base, np.float64)]
    d = unit((Z if direction is None else np.asarray(direction, np.float64)) + X * lean)
    for k in range(n):
        d = unit(d + rng.normal(0, wobble, 3) * np.array([1, 0.4, 1]) + X * bend / n)
        pts.append(pts[-1] + d * length / n)
    pts = np.array(pts)
    sc.stem(pts, r0, mat, r1)
    return pts


def along(pts, t):
    t = float(np.clip(t, 0, 1)) * (len(pts) - 1)
    i = min(int(t), len(pts) - 2)
    f = t - i
    return pts[i] * (1 - f) + pts[i + 1] * f, unit(pts[i + 1] - pts[i])


def facing(rng, tilt=0.35):
    """A blade normal mostly towards the camera."""
    return unit(-Y + rng.normal(0, tilt, 3))


def leaf_mat(sc, rng, base, tip=None, light=0.1, **kw):
    b = vary(base, rng, light)
    t = vary(tip, rng, light) if tip else b * 1.05
    return sc.material(Material(b, tip=t, **kw))


def side_dir(T, sgn, rng, az_sd=0.5, back=0.25):
    """A direction across stem T, left or right (sgn), turned randomly towards / away from the camera."""
    s = unit(np.cross(T, Y)) * sgn
    return rot(s, T, rng.normal(0, az_sd) + rng.uniform(-back, back))


def simple_spray(sc, base, rng, *, n, leaf_len, leaf_w, shape, color, tip=None, angle=0.9, droop=0.3,
                 twig_len=0.4, stem="#5a4a32", rosette=False, opposite=False, petiole=0.01, veins=8,
                 rib="#c8d090", rib_w=0.05, spot=0.25, sheen=0.3, cup=0.18, lean=0.0, size_fall=0.25,
                 twig_r=0.004, curl=0.0, direction=None):
    stem_m = sc.material(Material(stem, kind="stem"))
    pts = twig(sc, base, twig_len, stem_m, rng, lean=lean, r0=twig_r, r1=twig_r * 0.45, direction=direction)
    for i in range(n):
        t = (0.7 + 0.3 * (i / max(n - 1, 1))) if rosette else (0.12 + 0.86 * i / max(n - 1, 1))
        p, T = along(pts, t)
        pairs = (1, -1) if opposite else ((1 if i % 2 else -1),)
        for sgn in pairs:
            spread = angle * (rng.uniform(0.5, 1.6) if rosette else rng.uniform(0.85, 1.15))
            d = unit(T * math.cos(spread) + side_dir(T, sgn, rng) * math.sin(spread))
            mat = leaf_mat(sc, rng, color, tip, veins=veins, rib=rib, rib_width=rib_w, spot=spot, sheen=sheen,
                           vein_strength=0.1)
            size = (1.0 - size_fall * t) * rng.uniform(0.85, 1.1)
            sc.leaf(p, d, facing(rng), leaf_len * size, leaf_w * size, shape, mat,
                    droop=droop * rng.uniform(0.6, 1.3), cup=cup, curl=curl * rng.normal(), petiole=petiole,
                    stem_mat=stem_m, rows=12)
    if not rosette:
        mat = leaf_mat(sc, rng, color, tip, veins=veins, rib=rib, rib_width=rib_w, spot=spot, sheen=sheen)
        sc.leaf(pts[-1], unit(along(pts, 1.0)[1] + rng.normal(0, 0.1, 3)), facing(rng), leaf_len * 0.8,
                leaf_w * 0.8, shape, mat, droop=droop, cup=cup, petiole=petiole, stem_mat=stem_m)
    return pts


def pinnate(sc, p, D, N, rng, *, length, pairs, leaflet_len, leaflet_w, shape, color, tip=None, rachis=None,
            spread=1.15, droop=0.2, terminal=True, serrate=0, veins=6, rib="#b8c880", stem_m=None,
            alternate=0.15, bell=0.3, leaflet_droop=0.1, sheen=0.2, twist=0.0):
    """A pinnate compound leaf from p along D, its face towards N."""
    N = unit(N - D * np.dot(N, D))
    sm = stem_m if stem_m is not None else sc.material(Material(rachis or "#7a7a40", kind="stem"))
    side = unit(np.cross(N, D))
    pts = [p]
    d = D.copy()
    n = 10
    for k in range(n):
        d = unit(d - Z * droop * 0.12 + rng.normal(0, 0.01, 3))
        pts.append(pts[-1] + d * length / n)
    pts = np.array(pts)
    sc.stem(pts, max(0.0015, leaflet_w * 0.06), sm, max(0.0008, leaflet_w * 0.03))
    for k in range(pairs):
        t = 0.12 + 0.86 * (k + 0.5) / pairs
        size = 1.0 - bell * abs(t - 0.6) * 1.6
        for sgn in (1, -1):
            q, T = along(pts, min(1.0, t + sgn * alternate / pairs))
            ang = spread * rng.uniform(0.9, 1.1)
            dd = unit(T * math.cos(ang) + rot(side * sgn, T, rng.normal(0, 0.25)) * math.sin(ang))
            mat = leaf_mat(sc, rng, color, tip, veins=veins, rib=rib, rib_width=0.06, sheen=sheen, spot=0.2)
            sc.leaf(q, dd, N + rng.normal(0, 0.25, 3), leaflet_len * size * rng.uniform(0.9, 1.08),
                    leaflet_w * size, shape, mat, droop=leaflet_droop * rng.uniform(0.5, 1.5), cup=0.15,
                    curl=sgn * rng.uniform(-0.1, 0.25), serrate=serrate, rows=9, cols=5, twist=twist)
    if terminal:
        mat = leaf_mat(sc, rng, color, tip, veins=veins, rib=rib, rib_width=0.06, sheen=sheen)
        sc.leaf(pts[-1], unit(along(pts, 1.0)[1]), N, leaflet_len * 0.85, leaflet_w * 0.85, shape, mat,
                droop=leaflet_droop, serrate=serrate, rows=9, cols=5)
    return pts


def bipinnate(sc, p, D, N, rng, *, length, pinnae, leaflets, leaflet_len, leaflet_w, color, tip=None,
              shape="oblong", spread=1.0, droop=0.15, stem_m=None):
    """A bipinnate leaf: pinnae (side rachises) carrying small leaflets (rain tree, yellow flame)."""
    N = unit(N - D * np.dot(N, D))
    sm = stem_m if stem_m is not None else sc.material(Material("#6a6a3a", kind="stem"))
    side = unit(np.cross(N, D))
    pts = np.array([p + D * length * k / 6 - Z * droop * length * (k / 6) ** 2 * 0.3 for k in range(7)])
    sc.stem(pts, 0.0018, sm, 0.001)
    for k in range(pinnae):
        t = 0.25 + 0.75 * (k + 0.5) / pinnae
        for sgn in (1, -1):
            q, T = along(pts, t)
            plen = length * 0.55 * (1.0 - 0.35 * abs(t - 0.55))
            dd = unit(T * math.cos(spread) + side * sgn * math.sin(spread) + rng.normal(0, 0.08, 3))
            qs = np.array([q + dd * plen * j / 4 for j in range(5)])
            sc.stem(qs, 0.0011, sm, 0.0007)
            m = leaf_mat(sc, rng, color, tip, veins=0, rib_width=0.08, sheen=0.25, spot=0.1)
            for j in range(leaflets):
                tt = 0.1 + 0.88 * (j + 0.5) / leaflets
                c, T2 = along(qs, tt)
                s2 = unit(np.cross(N, T2))
                for s3 in (1, -1):
                    ld = unit(T2 * 0.45 + s2 * s3)
                    sc.leaf(c, ld, N + rng.normal(0, 0.2, 3), leaflet_len * (1 - 0.3 * tt) * rng.uniform(0.9, 1.1),
                            leaflet_w * (1 - 0.25 * tt), shape, m, droop=0.05, cup=0.1, rows=5, cols=3,
                            asym=0.15 * s3)
    return pts


def compound_spray(sc, base, rng, leaf_fn, *, n, twig_len, fan=0.5, stem="#5a4a32", twig_r=0.005, lean=0.0,
                   direction=None):
    """A twig ending in n compound leaves fanning out (neem, rain tree, cassia...)."""
    stem_m = sc.material(Material(stem, kind="stem"))
    pts = twig(sc, base, twig_len, stem_m, rng, lean=lean, r0=twig_r, r1=twig_r * 0.6, n=6, direction=direction)
    top, T = along(pts, 1.0)
    order = sorted(range(n), key=lambda k: rng.uniform())
    for k in order:
        f = (k / max(n - 1, 1) - 0.5) * 2
        d = unit(rot(T, Y, f * fan * 1.6) + rng.normal(0, 0.06, 3) + Y * rng.uniform(-0.3, 0.3))
        leaf_fn(sc, top - T * 0.01 * k, d, facing(rng, 0.25), rng, stem_m)
    return pts


# =============================================================================================
# Flowers
# =============================================================================================

def stamen_puff(sc, c, r, base_col, tip_col, rng, n=60):
    """A powder-puff head of stamens (rain tree): white bases, pink tips, a dome towards the viewer."""
    m = sc.material(Material(base_col, tip=tip_col, gradient=1.0, kind="stem"))
    for _ in range(n):
        d = unit(rng.normal(0, 1, 3) * np.array([1, 0.6, 1]) - Y * 0.4 + Z * 0.5)
        L = r * rng.uniform(0.7, 1.0)
        mid = c + d * L * 0.5 + rng.normal(0, r * 0.05, 3)
        sc.stem([c, mid, c + d * L], 0.0007, m, 0.0005)
    tipm = sc.material(Material(tip_col, kind="blob"))
    for _ in range(n // 3):
        d = unit(rng.normal(0, 1, 3) - Y * 0.4 + Z * 0.5)
        sc.blob(c + d * r * rng.uniform(0.8, 1.0), 0.0012, tipm, segs=6)


def raceme(sc, base, rng, *, length, n, flower_r, color, center, bud_col, stalk_col="#8a9a40", bud_share=0.3,
           pedicel=0.03):
    """A raceme growing up from base (Hang turns the cards down): open cup flowers first, buds at the tip."""
    sm = sc.material(Material(stalk_col, kind="stem"))
    pts = twig(sc, base, length, sm, rng, r0=0.0025, r1=0.0012, wobble=0.02)
    bud_m = sc.material(Material(bud_col, kind="blob"))
    for k in range(n):
        t = 0.08 + 0.92 * k / max(n - 1, 1)
        p, T = along(pts, t)
        sgn = 1 if k % 2 else -1
        d = unit(side_dir(T, sgn, rng, 0.8, 0.6) * 0.8 + T * 0.4)
        q = p + d * pedicel * (1.1 - 0.5 * t)
        sc.stem([p, q], 0.0008, sm)
        if t > 1.0 - bud_share:
            sc.blob(q, flower_r * (0.5 - 0.3 * (t - (1 - bud_share)) / bud_share), bud_m)
        else:
            pm = sc.material(Material(vary(color, rng, 0.08), tip=vary(color, rng, 0.08), kind="petal",
                                      center=center, center_size=0.35, margin=0.05, gradient=0.3))
            sc.flower(q, unit(-Y * 0.8 + d * 0.5 + rng.normal(0, 0.2, 3)), 5, flower_r, flower_r * 0.75, pm,
                      cup=0.45, center_mat=sc.material(Material("#c08010", kind="blob")), center_r=flower_r * 0.2,
                      roll=rng.uniform(0, 6))


def corymb(sc, c, rng, *, r, n, colors, stamen_col, flower_r, petals=4, stamen_len=0.0, bud_col=None):
    """A dense rounded head of flowers on pedicels from one point (asoka)."""
    sm = sc.material(Material("#8a4a30", kind="stem"))
    stam = sc.material(Material(stamen_col, kind="stem"))
    items = []
    for k in range(n):
        d = unit(rng.normal(0, 1, 3) * np.array([1, 0.5, 0.8]) - Y * 0.6 + Z * 0.6)
        L = r * math.sqrt(rng.uniform(0.2, 1.0))
        items.append((float(np.dot(d * L, Y)), d, L))
    for _yy, d, L in sorted(items, key=lambda x: -x[0]):
        q = c + d * L
        sc.stem([c, q], 0.0009, sm)
        if bud_col is not None and rng.uniform() < 0.3:
            sc.blob(q, flower_r * 0.35, sc.material(Material(bud_col, kind="blob")))
            continue
        col = colors[int(rng.integers(len(colors)))]
        pm = sc.material(Material(vary(col, rng, 0.08), kind="petal", margin=0.05, gradient=0.2))
        sc.flower(q, unit(d - Y), petals, flower_r, flower_r * 0.8, pm, cup=0.15, roll=rng.uniform(0, 6))
        if stamen_len:
            for _ in range(4):
                e = unit(d * 0.5 - Y * 0.6 + rng.normal(0, 0.4, 3))
                sc.stem([q, q + e * stamen_len * 0.5, q + e * stamen_len + Z * stamen_len * 0.15], 0.0005, stam)


def trumpet(sc, c, d, rng, *, length, color, throat, tube_col=None):
    """A trumpet flower (tabebuia): a flaring tube and five frilled lobes."""
    tm = sc.material(Material(tube_col or color, tip=color, gradient=0.6, kind="stem"))
    end = c + d * length * 0.6
    sc.stem([c, c + d * length * 0.3, end], length * 0.06, tm, length * 0.14)
    pm = sc.material(Material(vary(color, rng, 0.08), kind="petal", center=throat, center_size=0.35, margin=0.04,
                              gradient=0.2))
    sc.flower(end, unit(d - Y * 0.5), 5, length * 0.42, length * 0.42, pm, cup=-0.15, roll=rng.uniform(0, 6),
              shape="round")


# =============================================================================================
# Atlases per species (sprays at real size)
# =============================================================================================

def branchlets(spray, *, length, n_sub, cell, seed, cols=2, rows=2, px=1024, angle=0.85, stem="#5a4a32",
               r0=0.008, tip=True):
    """An atlas of leafy branchlets (what one card shows in game, like stock trees): a `length` m branch
    with `n_sub` true-size sprays alternating along it. spray(sc, p, direction, rng, k) draws one."""
    def b(sc, base, cellsize, i):
        rng = sc.rng
        sm = sc.material(Material(stem, kind="stem"))
        pts = twig(sc, base, length * rng.uniform(0.85, 1.0), sm, rng, lean=rng.normal(0, 0.06), r0=r0,
                   r1=r0 * 0.4, n=12, wobble=0.02)
        for k in range(n_sub):
            t = 0.22 + 0.68 * k / max(n_sub - 1, 1) + rng.uniform(-0.04, 0.04)
            p, T = along(pts, t)
            sgn = 1 if (k + i) % 2 else -1
            a = angle * rng.uniform(0.8, 1.2)
            d = unit(T * math.cos(a) + side_dir(T, sgn, rng, 0.35, 0.2) * math.sin(a))
            spray(sc, p, d, rng, k)
        if tip:
            spray(sc, pts[-1], along(pts, 1.0)[1], rng, n_sub)
    return pp.atlas([b], cols, rows, cell, px=px, seed=seed)


def atlas_na():
    def spray(sc, p, d, rng, k):
        simple_spray(sc, p, rng, n=8, opposite=True, leaf_len=0.11, leaf_w=0.026, shape="linear",
                     color="#26402a", tip="#2e4a30", angle=0.75, droop=0.35, twig_len=0.26, veins=0,
                     rib="#a8b8a0", rib_w=0.07, sheen=0.5, petiole=0.006, direction=d, twig_r=0.003)
    return branchlets(spray, length=0.7, n_sub=5, cell=1.15, seed=11)


def atlas_na_flush():
    def b(sc, base, cell, i):
        rng = sc.rng
        simple_spray(sc, base, rng, n=8, opposite=True, leaf_len=0.11, leaf_w=0.024, shape="linear",
                     color="#b8303c" if i % 2 else "#d0606a", tip="#9a2838", angle=0.25, droop=1.2,
                     twig_len=0.2, veins=0, rib="#e0a0a0", rib_w=0.05, sheen=0.2, spot=0.0, petiole=0.004)
    return pp.atlas([b], 2, 2, 0.26, px=512, seed=12)


def atlas_na_flowers():
    def b(sc, base, cell, i):
        rng = sc.rng
        sm = sc.material(Material("#4a3a28", kind="stem"))
        pts = twig(sc, base, 0.12, sm, rng)
        top, T = along(pts, 1.0)
        for k in range(2):
            m = leaf_mat(sc, rng, "#26402a", veins=0, rib="#a8b8a0", rib_width=0.07, sheen=0.5)
            sc.leaf(along(pts, 0.4)[0], unit(T + X * (1 if k else -1) * 1.2), facing(rng), 0.1, 0.024, "linear", m,
                    droop=0.3)
        pm = sc.material(Material("#f4f2ea", tip="#fbfaf4", kind="petal", margin=0.06, gradient=0.3))
        sc.flower(top + Z * 0.02, unit(-Y + Z * 0.3), 4, 0.035, 0.034, pm, cup=0.3, roll=rng.uniform(0, 6),
                  shape="round")
        stam = sc.material(Material("#f0c020", kind="stem"))
        for _ in range(40):
            e = unit(-Y * 0.8 + rng.normal(0, 0.5, 3))
            sc.stem([top + Z * 0.02 - Y * 0.005, top + Z * 0.02 + e * 0.014], 0.0004, stam)
    return pp.atlas([b], 2, 2, 0.26, px=512, seed=13)


def _neem_leaf(sc, p, D, N, rng, sm):
    pinnate(sc, p, D, N, rng, length=rng.uniform(0.24, 0.32), pairs=6, leaflet_len=0.065, leaflet_w=0.017,
            shape="falcate", color="#3f6a24", tip="#4f7a2c", serrate=9, veins=0, rib="#a8c070", spread=1.1,
            droop=0.5, leaflet_droop=0.2, stem_m=sm, twist=0.3)


def atlas_kohomba():
    def spray(sc, p, d, rng, k):
        compound_spray(sc, p, rng, _neem_leaf, n=4, twig_len=0.08, fan=0.5, direction=d)
    return branchlets(spray, length=0.8, n_sub=4, cell=1.35, seed=21)


def atlas_kumbuk():
    def spray(sc, p, d, rng, k):
        simple_spray(sc, p, rng, n=7, leaf_len=0.13, leaf_w=0.05, shape="elliptic", color="#3a5a26",
                     tip="#466a2c", angle=1.0, droop=0.3, twig_len=0.32, veins=10, rib="#c8d090", rib_w=0.05,
                     sheen=0.3, petiole=0.008, opposite=bool(k % 2), direction=d, twig_r=0.003)
    return branchlets(spray, length=0.8, n_sub=5, cell=1.45, seed=31, angle=1.0)


def atlas_amba():
    def spray(sc, p, d, rng, k):
        simple_spray(sc, p, rng, n=12, rosette=True, leaf_len=0.24, leaf_w=0.05, shape="lance",
                     color="#20381c", tip="#2a4422", angle=0.95, droop=0.45, twig_len=0.2, veins=14,
                     rib="#d8d8a0", rib_w=0.05, sheen=0.55, petiole=0.03, size_fall=0.0, twig_r=0.005, direction=d)
    return branchlets(spray, length=0.75, n_sub=4, cell=1.25, seed=41, angle=0.7)


def atlas_amba_flush():
    def b(sc, base, cell, i):
        rng = sc.rng
        simple_spray(sc, base, rng, n=9, rosette=True, leaf_len=0.2, leaf_w=0.04, shape="lance",
                     color=["#8a4a2a", "#a07040", "#7a5a30"][i % 3], tip="#b08a50", angle=0.35, droop=1.3,
                     twig_len=0.12, veins=12, rib="#e8c890", rib_w=0.05, sheen=0.2, spot=0.0, petiole=0.02,
                     size_fall=0.0)
    return pp.atlas([b], 2, 2, 0.45, px=512, seed=42)


def atlas_del():
    def spray(sc, base, D, rng, k):
        sm = sc.material(Material("#6a6448", kind="stem"))
        pts = twig(sc, base, 0.1, sm, rng, r0=0.012, r1=0.01, n=3, direction=D)
        top, T = along(pts, 1.0)
        for k in range(3):
            d = unit(rot(T, Y, (k - 1) * 0.9) + rng.normal(0, 0.08, 3))
            m = leaf_mat(sc, rng, "#24451c", "#2c5222", veins=7, vein_slant=0.4, vein_strength=0.25,
                         rib="#d8e0a0", rib_width=0.03, sheen=0.5, spot=0.2)
            sc.leaf(top, d, facing(rng, 0.2), rng.uniform(0.36, 0.44), 0.3, "ovate", m, droop=0.25, cup=0.12,
                    petiole=0.06, stem_mat=sm, rows=30, cols=9, lobes=3.0)
    return branchlets(spray, length=0.8, n_sub=2, cell=1.5, seed=51, angle=0.7, r0=0.014)


def _rain_leaf(sc, p, D, N, rng, sm):
    bipinnate(sc, p, D, N, rng, length=rng.uniform(0.22, 0.3), pinnae=3, leaflets=4, leaflet_len=0.035,
              leaflet_w=0.022, color="#2c5420", tip="#3a6428", shape="rhomboid", spread=0.9, stem_m=sm)


def atlas_rain_tree():
    def spray(sc, p, d, rng, k):
        compound_spray(sc, p, rng, _rain_leaf, n=4, twig_len=0.08, fan=0.55, direction=d)
    return branchlets(spray, length=0.8, n_sub=4, cell=1.35, seed=61)


def atlas_rain_tree_flowers():
    def b(sc, base, cell, i):
        rng = sc.rng
        sm = sc.material(Material("#6a5a30", kind="stem"))
        pts = twig(sc, base, 0.08, sm, rng)
        top, _T = along(pts, 1.0)
        for k in range(int(rng.integers(2, 4))):
            c = top + np.array([rng.normal(0, 0.03), -0.01 * k, rng.uniform(0.02, 0.07)])
            sc.stem([top, c], 0.001, sm)
            stamen_puff(sc, c, rng.uniform(0.028, 0.036), "#f4eee8", vary("#e0407a", rng, 0.1), rng)
    return pp.atlas([b], 2, 2, 0.16, px=512, seed=62)


def _cassia_leaf(sc, p, D, N, rng, sm):
    pinnate(sc, p, D, N, rng, length=rng.uniform(0.25, 0.32), pairs=4, leaflet_len=0.11, leaflet_w=0.05,
            shape="ovate", color="#466a24", tip="#56782c", terminal=False, veins=9, rib="#c8d890", spread=1.0,
            droop=0.3, leaflet_droop=0.1, stem_m=sm)


def atlas_ehela():
    def spray(sc, p, d, rng, k):
        compound_spray(sc, p, rng, _cassia_leaf, n=2, twig_len=0.08, fan=0.5, direction=d)
    return branchlets(spray, length=0.85, n_sub=3, cell=1.5, seed=71)


def atlas_ehela_flowers():
    def b(sc, base, cell, i):
        raceme(sc, base, sc.rng, length=sc.rng.uniform(0.3, 0.38), n=26, flower_r=0.022, color="#f6c814",
               center="#e8a010", bud_col="#e8c030", bud_share=0.35)
    return pp.atlas([b], 4, 1, 0.12, px=512, seed=72, height_px=512)


def _pelto_leaf(sc, p, D, N, rng, sm):
    bipinnate(sc, p, D, N, rng, length=rng.uniform(0.26, 0.32), pinnae=5, leaflets=8, leaflet_len=0.024,
              leaflet_w=0.009, color="#1e3e18", tip="#28481e", shape="elliptic", spread=1.0, stem_m=sm)


def atlas_peltophorum():
    def spray(sc, p, d, rng, k):
        compound_spray(sc, p, rng, _pelto_leaf, n=3, twig_len=0.08, fan=0.4, direction=d)
    return branchlets(spray, length=0.75, n_sub=4, cell=1.5, seed=81)


def atlas_peltophorum_flowers():
    def b(sc, base, cell, i):
        rng = sc.rng
        sm = sc.material(Material("#7a3a20", kind="stem"))
        pts = twig(sc, base, rng.uniform(0.25, 0.3), sm, rng, r0=0.002, r1=0.001)
        bud = sc.material(Material("#7a3418", kind="blob"))
        for k in range(14):
            t = 0.2 + 0.8 * k / 13
            p, T = along(pts, t)
            sgn = 1 if k % 2 else -1
            q = p + unit(side_dir(T, sgn, rng, 0.6) + T * 0.6) * 0.04 * (1.1 - t)
            sc.stem([p, q], 0.0008, sm)
            for j in range(3):
                c = q + rng.normal(0, 0.008, 3)
                if t > 0.75 or rng.uniform() < 0.3:
                    sc.blob(c, 0.004, bud)
                else:
                    pm = sc.material(Material(vary("#f2c41a", rng, 0.08), kind="petal", center="#c86a10",
                                              center_size=0.25, margin=0.05))
                    sc.flower(c, unit(-Y + rng.normal(0, 0.3, 3)), 5, 0.016, 0.014, pm, cup=0.1,
                              roll=rng.uniform(0, 6), shape="petal")
    return pp.atlas([b], 4, 1, 0.12, px=512, seed=82, height_px=512)


def _tabebuia_leaf(sc, p, D, N, rng, sm):
    end = p + D * 0.08
    sc.stem([p, end], 0.0015, sm)
    side = unit(np.cross(unit(N - D * np.dot(N, D)), D))
    for k in range(5):
        f = (k / 4 - 0.5) * 2
        d = unit(D + side * f * 0.9)
        m = leaf_mat(sc, rng, "#3a5e24", "#466c2a", veins=8, rib="#c0d088", rib_width=0.05, sheen=0.4)
        size = 1.0 - 0.35 * abs(f)
        sc.leaf(end, d, N + rng.normal(0, 0.2, 3), 0.15 * size, 0.06 * size, "elliptic", m, droop=0.15,
                petiole=0.01, stem_mat=sm, rows=9)


def atlas_tabebuia():
    def spray(sc, p, d, rng, k):
        compound_spray(sc, p, rng, _tabebuia_leaf, n=3, twig_len=0.1, fan=0.55, direction=d)
    return branchlets(spray, length=0.7, n_sub=3, cell=1.2, seed=91)


def atlas_tabebuia_flowers():
    def cluster(sc, base, D, rng, k):
        sm = sc.material(Material("#6a5a40", kind="stem"))
        pts = twig(sc, base, 0.08, sm, rng, direction=D)
        top, _ = along(pts, 1.0)
        n = int(rng.integers(9, 14))
        dirs = sorted([unit(Z * 0.8 + rng.normal(0, 0.6, 3) - Y * 0.5) for _ in range(n)],
                      key=lambda d: -float(np.dot(d, Y)))
        for d in dirs:
            c = top + d * 0.04
            sc.stem([top, c], 0.001, sm)
            trumpet(sc, c, d, rng, length=rng.uniform(0.06, 0.075), color=vary("#e27ab4", rng, 0.12, 0.02),
                    throat="#f8e478", tube_col="#d898c0")
        bud = sc.material(Material("#b06090", kind="blob"))
        for _ in range(4):
            sc.blob(top + unit(Z + rng.normal(0, 0.6, 3)) * 0.05, 0.006, bud)
    return branchlets(cluster, length=0.3, n_sub=2, cell=0.62, seed=92, px=1024, angle=0.7, r0=0.005)


def _asoka_leaf(sc, p, D, N, rng, sm, young=False):
    pinnate(sc, p, D, N, rng, length=rng.uniform(0.22, 0.3), pairs=4, leaflet_len=0.17, leaflet_w=0.035,
            shape="linear", color="#c89aa0" if young else "#1e3a1a", tip="#b88890" if young else "#264420",
            terminal=False, veins=0 if young else 10, rib="#e0c8c8" if young else "#a8b880",
            spread=0.45 if young else 0.8, droop=1.6 if young else 0.6, leaflet_droop=0.9 if young else 0.35,
            stem_m=sm, sheen=0.4)


def atlas_asoka():
    def spray(sc, p, d, rng, k):
        compound_spray(sc, p, rng, _asoka_leaf, n=2, twig_len=0.08, fan=0.45, direction=d)
    return branchlets(spray, length=0.75, n_sub=3, cell=1.45, seed=101)


def atlas_asoka_flush():
    def b(sc, base, cell, i):
        compound_spray(sc, base, sc.rng, lambda *a: _asoka_leaf(*a, young=True), n=2, twig_len=0.06, fan=0.3)
    return pp.atlas([b], 2, 2, 0.5, px=512, seed=103)


def atlas_asoka_flowers():
    def b(sc, base, cell, i):
        rng = sc.rng
        sm = sc.material(Material("#5a4030", kind="stem"))
        pts = twig(sc, base, 0.05, sm, rng)
        corymb(sc, along(pts, 1.0)[0] + Z * 0.02, rng, r=0.08, n=48,
               colors=["#f5a020", "#f08020", "#e85020", "#d82a1c", "#c81818"], stamen_col="#d02030",
               flower_r=0.014, petals=4, stamen_len=0.035, bud_col="#d84020")
    return pp.atlas([b], 2, 2, 0.22, px=512, seed=104)


# -- palms ------------------------------------------------------------------------------------

def frond_texture(*, length, half_width, pairs, leaflet_w, angle, droop, color, tip, rachis, seed, bare=0.12,
                  torn=0.05, px=(512, 1024), curl=0.0, dry=False):
    """A palm frond seen from above: rachis up the middle (base at the bottom), leaflets to both sides,
    reaching the edges where the frond is widest. Rendered at real size, then fitted to px."""
    from PIL import Image
    sc = pp.Scene(seed)
    rng = sc.rng
    rm = sc.material(Material(rachis, tip=pp.mix(rachis, color, 0.3), gradient=0.7, kind="stem"))
    pts = np.array([[0.0, 0.0, -length + length * k / 30] for k in range(31)])
    sc.stem(pts, 0.025, rm, 0.004)
    for k in range(pairs):
        t = bare + (1 - bare) * (k + 0.5) / pairs
        prof = math.sin(math.pi * min(1.0, (t - bare) / (1 - bare) * 0.92 + 0.06)) ** 0.6
        for sgn in (1, -1):
            if rng.uniform() < torn:
                continue
            a = angle + rng.normal(0, 0.05)
            d = unit(X * sgn * math.sin(a) + Z * math.cos(a))
            L = half_width * prof / max(math.sin(a), 0.3) * rng.uniform(0.9, 1.0)
            p = np.array([sgn * 0.01, 0.0, -length + t * length])
            c = vary(color, rng, 0.12, 0.02)
            if dry:
                c = pp.mix(c, "#6a5030", rng.uniform(0, 0.6))
            m = sc.material(Material(c, tip=vary(tip, rng, 0.1), rib=pp.mix(c, "#e8e0a0", 0.4), rib_width=0.12,
                                     spot=0.4 if dry else 0.15, sheen=0.35, gradient=0.5))
            sc.leaf(p, d, -Y + rng.normal(0, 0.15, 3), L, leaflet_w * rng.uniform(0.85, 1.1), "linear", m,
                    droop=droop * rng.uniform(0.6, 1.2), cup=0.3, curl=-sgn * curl, rows=10, cols=3)
    ppm = px[1] / length
    W = int(round(2 * half_width * ppm))
    col, op, nm = sc.render((W, px[1]), ppm, (-half_width, 0.0), seed, ao=0.25)
    return tuple(im.resize(px, Image.LANCZOS) for im in (col, op, nm))


def frond_coconut():
    return frond_texture(length=5.2, half_width=1.0, pairs=95, leaflet_w=0.035, angle=0.95, droop=0.1,
                         color="#5e7e24", tip="#7a9030", rachis="#c8b462", seed=111)


def frond_coconut_dry():
    return frond_texture(length=5.0, half_width=0.8, pairs=80, leaflet_w=0.028, angle=0.6, droop=0.3,
                         color="#9a8448", tip="#7a6438", rachis="#a08a58", seed=113, torn=0.25, dry=True)


def frond_areca():
    return frond_texture(length=2.2, half_width=0.6, pairs=34, leaflet_w=0.045, angle=0.75, droop=0.15,
                         color="#3f7a24", tip="#4a8428", rachis="#a8b058", seed=121, torn=0.02)


# =============================================================================================
# Graph building
# =============================================================================================

class Doc:
    def __init__(self, **tree):
        self.doc = {"generators": []}
        self.root = self.add("Tree", None, "Tree", 0, **tree)

    def add(self, type_, parent, name, seed, **props):
        p = {k.replace("_pct", " %").replace("_", " "): v for k, v in props.items()}
        g = graph.make_generator(self.doc, type_, parent, name, p, seed=seed)
        self.doc["generators"].append(g)
        return g["id"]


def trunk(D, length, radius, *, taper=0.6, flare=0.6, flare_h=0.8, lean=3.0, noise=0.12, rise=0.02, squash=1.0,
          sides=(12, 8, 5), segs=(16, 8, 4), material="bark"):
    return D.add("Branch", D.root, "Trunk", 1, Mode="Parent", Count=1.0, Azimuth="Random", Rotation_Jitter=0.0,
                 Length={"v": length, "var": length * 0.1}, Length_pct=0.0,
                 Start_Angle={"v": lean, "var": lean * 0.5, "curve": FLAT}, Gravity=0.0,
                 Rise={"v": rise, "curve": FLAT}, Noise={"v": noise, "curve": FLAT},
                 Radius={"v": radius, "var": radius * 0.08}, Radius_pct=0.0, Radius_By_Length=0.0, Taper=taper,
                 Flare=flare, Flare_Height=flare_h, Squash=squash, Wind_Weight=0.0, Material=material,
                 Sides=sides[0], Mid_Sides=sides[1], Far_Sides=sides[2], Segments=segs[0], Mid_Segments=segs[1],
                 Far_Segments=segs[2])


def leaves(D, parent, name, size, *, seed, material="leaves", mode="Interval", interval=0.3, count=1.0, first=20.0,
           last=100.0, orientation="Cluster", spread=0.55, hang=0.0, start=0.0, start_var=20.0, mid=50.0, far=22.0,
           knockout=0.0, var=0.18, size_curve=None, normal_bend=0.55, sky=0.0, puff=0.0, cull=0.0):
    return D.add("Leaf", parent, name, seed, Mode=mode, Count={"v": float(count), "var": 0.0}, First_pct=first,
                 Last_pct=last, Interval=interval, Azimuth="Golden", Rotation_Jitter=30.0, Position_Jitter=1.0,
                 Knockout_pct=knockout, Size={"v": size, "var": size * var, "curve": size_curve or FLAT},
                 Orientation=orientation, Spread=spread, Hang=hang, Start_Angle={"v": start, "var": start_var},
                 Material=material, Far_Material="", Mid_Keep_pct=mid, Far_Keep_pct=far, Normal_Bend=normal_bend,
                 Sky_Influence=sky, Parent_Puffiness=puff, Overlap_Cull_pct=cull)


def fruit(D, parent, name, *, seed, shape, length, width_pct, material="fruit", mode="Tip", count=1.0,
          interval=1.0, first=0.0, last=100.0, cluster=1, spread=0.6, stalk=0.05, hang=0.9, knockout=0.0,
          sides=8, rings=6, mid=60.0, far=0.0, bend=0.0):
    return D.add("Fruit", parent, name, seed, Mode=mode, Count={"v": float(count), "var": 0.0}, Interval=interval,
                 First_pct=first, Last_pct=last, Knockout_pct=knockout, Shape=shape,
                 Length={"v": length, "var": length * 0.12}, Width_pct=width_pct, Cluster=cluster,
                 Cluster_Spread=spread, Stalk=stalk, Hang=hang, Material=material, Bend=bend, Fruit_Sides=sides,
                 Fruit_Rings=rings, Mid_Keep_pct=mid, Far_Keep_pct=far)


def cap(D, parent, seed):
    return D.add("Cap", parent, "Caps", seed)


def round_crown():
    return [[0, 0.75], [0.25, 1.0], [0.6, 0.85], [0.85, 0.55], [1, 0.25]]


RAMP = [[0, 0], [1, 1]]


def _up(start):
    return [[0, 0], [start, 0], [1, 1]]


def _lod(sides, segs, keep=(100.0, 100.0)):
    return dict(Sides=sides[0], Mid_Sides=sides[1], Far_Sides=sides[2], Segments=segs[0],
                Mid_Segments=segs[1], Far_Segments=segs[2], Mid_Keep_pct=keep[0], Far_Keep_pct=keep[1])


def broadleaf(L, *, bole, R, H, limbs=4.0, limb_angle=35.0, limb_reach=1.0, limb_droop=0.15, kink=1.4,
              leader=False, side_limbs=2.0, boughs=4.0, bough_angle=45.0, bough_pct=55.0, branches=7.0,
              branch_angle=50.0, branch_pct=45.0, droop=0.35, crown=None, twigs=4.0, twig_len=0.7,
              twig_angle=50.0, interval=0.32, hang=0.15, spread=0.55, sky=0.35, flare=0.35, buttress=5,
              buttress_depth=0.35, roots=0.0, lobes=0, squash=1.0, lean=3.0, sink=0.4, bough_rise=0.04,
              limb_first=None, limb_mode=None, limb_pct=40.0, outer=35.0, relief=1.0, twist=25.0, extra=None):
    """
    A broadleaf crown grown like SpeedTree's broadleaf templates (and real decurrent trees): a bole that
    forks (or a leader for excurrent crowns) into crooked limbs (Early Noise kinks, arching under gravity),
    each splitting into boughs, branches and twigs, so the structure thins over five orders instead of
    sticks ending in tufts. Leaf sprays sit along the outer twigs and branches (a shell with depth and
    holes) rather than in balls at the tips. Returns (Doc, ids).
    """
    D = Doc(Sink=sink)
    crown = crown or round_crown()
    # Bark relief on the big wood (SpeedTree's displacement): furrowed ridges in a spiral grain, gnarls,
    # swelling and creases where branches leave
    limb_relief = dict(Ridges=relief * 0.1, Ridge_Spacing=0.08, Ridge_Twist=twist, Ridge_Wander=0.6,
                       Gnarl=relief * 0.16, Gnarl_Scale=0.45, Fork_Swell=0.8, Wrinkles=relief * 0.09)
    t = D.add("Branch", D.root, "Trunk", 1, Mode="Parent", Count=1.0, Azimuth="Random", Rotation_Jitter=0.0,
              Length={"v": H if leader else bole, "var": (H if leader else bole) * 0.1}, Length_pct=0.0,
              Start_Angle={"v": lean, "var": lean * 0.6, "curve": FLAT}, Gravity=0.0, Rise={"v": 0.02, "curve": FLAT},
              Noise={"v": 0.06, "curve": FLAT}, Late_Noise={"v": 0.12, "curve": RAMP}, Late_Turbulence=0.6,
              Late_Smooth=0.3, Early_Noise={"v": 0.6 if leader else 0.3, "curve": _up(0.3)}, Early_Threshold=0.4,
              Radius={"v": R, "var": R * 0.08}, Radius_pct=0.0, Radius_By_Length=0.0,
              Taper=0.9 if leader else 0.35, Flare=flare, Flare_Height=round(max(0.35, R * 1.2), 2),
              Squash=squash, Buttress=buttress, Buttress_Depth=buttress_depth, Buttress_Jitter=0.6,
              Lobes=lobes, Lobe_Depth={"v": 0.08, "curve": [[0, 1], [0.3, 0.3], [1, 0.1]]},
              Roughness=0.03, Roughness_Scale=round(max(R * 1.2, 0.15), 2), Wind_Weight=0.0,
              Ridges=relief * 0.13, Ridge_Spacing=round(max(0.1, R * 0.4), 3), Ridge_Twist=twist, Ridge_Wander=0.6,
              Gnarl=relief * 0.13, Gnarl_Scale=round(max(0.4, R * 1.6), 2), Fork_Swell=0.8, Wrinkles=relief * 0.1,
              **_lod((30, 12, 6), (36, 12, 5)))
    if roots:
        D.add("Roots", t, "Roots", 9, Count={"v": roots, "var": 1.0}, Length=round(max(0.6, R * 3.0), 2),
              Radius_pct=42.0, Ground_Depth=0.5, Early_Noise=0.8, Sides=5, Mid_Sides=4, Segments=5,
              Mid_Segments=3)
    weld = dict(Weld_Lower=0.31, Weld_Spread=0.4)
    if leader:
        lm = D.add("Branch", t, "Limbs", 2, Mode=limb_mode or "Absolute", Count={"v": limbs, "var": limbs * 0.1},
                   First_pct=limb_first if limb_first is not None else 22.0, Last_pct=96.0, Azimuth="Golden",
                   Rotation_Jitter=20.0, Position_Jitter=0.7, Length=0.0,
                   Length_pct={"v": limb_pct, "var": limb_pct * 0.15, "curve": crown},
                   Start_Angle={"v": limb_angle, "var": 10.0, "curve": [[0, 1.1], [1, 0.6]]},
                   Gravity={"v": limb_droop, "var": limb_droop * 0.3, "curve": RAMP}, Rise=0.03,
                   Noise={"v": 0.15, "curve": FLAT}, Early_Noise={"v": kink, "curve": FLAT}, Early_Threshold=0.3,
                   Late_Noise={"v": 0.25, "curve": RAMP}, Late_Turbulence=0.9, Radius=0.0, Radius_pct=45.0,
                   Radius_By_Length=0.8, Taper=0.85, Wind_Weight=0.1, Gnarl=relief * 0.08, Gnarl_Scale=0.4,
                   Fork_Swell=0.5, **weld, **_lod((7, 4, 3), (9, 4, 2), (100.0, 60.0)))
    side = None
    if not leader:
        reach = (H - bole) * limb_reach
        lm = D.add("Branch", t, "Limbs", 2, Mode="Tip", Count={"v": limbs, "var": 0.7}, Azimuth="Even",
                   Rotation_Jitter=25.0, Length={"v": reach, "var": reach * 0.15}, Length_pct=0.0,
                   Start_Angle={"v": limb_angle, "var": 10.0, "curve": FLAT},
                   Gravity={"v": limb_droop, "var": limb_droop * 0.4, "curve": RAMP}, Rise={"v": 0.07, "curve": FLAT},
                   Noise={"v": 0.15, "curve": FLAT}, Early_Noise={"v": kink * 0.8, "curve": FLAT}, Early_Threshold=0.3,
                   Late_Noise={"v": 0.3, "curve": RAMP}, Late_Turbulence=0.9, Late_Smooth=0.3, Radius=0.0,
                   Radius_pct=74.0, Radius_By_Length=0.3, Taper=0.82, Wind_Weight=0.08, Roughness=0.02,
                   **limb_relief, **weld, **_lod((16, 8, 4), (26, 9, 3)))
        if side_limbs:
            # A limb or two off the bole below the fork (no crown splits into a clean star)
            side = D.add("Branch", t, "Side Limbs", 12, Mode="Absolute", Count={"v": side_limbs, "var": 0.8},
                  First_pct=55.0, Last_pct=92.0, Azimuth="Golden", Rotation_Jitter=40.0,
                  Length={"v": reach * 0.55, "var": reach * 0.12}, Length_pct=0.0,
                  Start_Angle={"v": limb_angle + 15.0, "var": 10.0}, Gravity={"v": limb_droop, "curve": RAMP},
                  Rise={"v": 0.1, "curve": FLAT}, Noise={"v": 0.15, "curve": FLAT},
                  Early_Noise={"v": kink * 0.8, "curve": FLAT}, Early_Threshold=0.3, Late_Noise={"v": 0.3, "curve": RAMP},
                  Late_Turbulence=0.9, Late_Smooth=0.3, Radius=0.0, Radius_pct=48.0, Radius_By_Length=0.3, Taper=0.85,
                  Wind_Weight=0.1, **limb_relief, **weld, **_lod((12, 6, 3), (18, 7, 2)))
    parents = [lm] + ([side] if side else [])
    ids = {"trunk": t, "limbs": lm, "boughs": [], "branches": [], "twigs": []}
    for i, par in enumerate(parents):
        sfx = "" if i == 0 else " (side)"
        bo = D.add("Branch", par, "Boughs" + sfx, 3 + 10 * i, Mode="Proportional",
                   Count={"v": boughs, "var": boughs * 0.2}, First_pct=18.0, Last_pct=92.0, Azimuth="Alternate",
                   Rotation_Jitter=35.0, Position_Jitter=0.8, Length=0.0,
                   Length_pct={"v": bough_pct, "var": bough_pct * 0.18, "curve": [[0, 1], [0.6, 0.85], [1, 0.45]]},
                   Start_Angle={"v": bough_angle, "var": 12.0, "curve": FLAT},
                   Gravity={"v": droop, "var": droop * 0.3, "curve": RAMP}, Rise=bough_rise,
                   Noise={"v": 0.2, "curve": FLAT}, Early_Noise={"v": kink * 0.9, "curve": FLAT}, Early_Threshold=0.3,
                   Late_Noise={"v": 0.25, "curve": RAMP}, Late_Turbulence=1.0, Radius=0.0, Radius_pct=62.0,
                   Radius_By_Length=0.6, Taper=0.85, Wind_Weight=0.2, Weld_Lower=0.25, Weld_Spread=0.35,
                   Gnarl=relief * 0.14, Gnarl_Scale=0.35, Fork_Swell=0.6, Ridge_Twist=twist,
                   **_lod((8, 5, 3), (10, 4, 2), (80.0, 35.0)))
        br = D.add("Branch", bo, "Branches" + sfx, 4 + 10 * i, Mode="Proportional",
                   Count={"v": branches, "var": branches * 0.2}, First_pct=15.0, Last_pct=96.0, Azimuth="Alternate",
                   Rotation_Jitter=35.0, Position_Jitter=0.8, Length=0.4,
                   Length_pct={"v": branch_pct, "var": branch_pct * 0.2, "curve": [[0, 1], [1, 0.35]]},
                   Start_Angle={"v": branch_angle, "var": 12.0, "curve": FLAT},
                   Gravity={"v": droop * 0.8, "curve": FLAT}, Rise=0.03, Noise={"v": 0.3, "curve": FLAT},
                   Early_Noise={"v": kink * 0.7, "curve": FLAT}, Early_Threshold=0.35, Radius=0.0, Radius_pct=50.0,
                   Radius_By_Length=0.5, Taper=0.85, Wind_Weight=0.3, **_lod((4, 3, 3), (3, 2, 1), (40.0, 0.0)),
                   Min_Radius=0.012)
        tw = D.add("Branch", br, "Twigs" + sfx, 5 + 10 * i, Mode="Proportional",
                   Count={"v": twigs, "var": twigs * 0.25}, First_pct=20.0, Last_pct=95.0, Azimuth="Alternate",
                   Rotation_Jitter=40.0, Position_Jitter=0.9, Length={"v": twig_len, "var": twig_len * 0.3},
                   Length_pct={"v": 8.0, "curve": [[0, 1], [1, 0.4]]},
                   Start_Angle={"v": twig_angle, "var": 12.0, "curve": FLAT}, Gravity={"v": droop * 0.6, "curve": FLAT},
                   Rise=0.04, Noise={"v": 0.35, "curve": FLAT}, Radius_pct=50.0, Radius_By_Length=0.0, Taper=0.8,
                   Wind_Weight=0.3, Skin="Spine Only", Mid_Keep_pct=0.0, Far_Keep_pct=0.0)
        ids["boughs"].append(bo)
        ids["branches"].append(br)
        ids["twigs"].append(tw)
        cap(D, bo, 6 + 10 * i)
    cap(D, lm, 7)
    s = L["leaves"]
    leaves(D, lm, "Limb Tips", s, seed=19, mode="Tip", count=3.0, start=25.0, start_var=25.0, hang=hang,
           spread=spread, sky=sky)
    lv = dict(hang=hang, spread=spread, sky=sky)
    for i, (br, tw) in enumerate(zip(ids["branches"], ids["twigs"])):
        sfx = "" if i == 0 else " (side)"
        leaves(D, tw, "Twig Leaves" + sfx, s, seed=20 + 10 * i, interval=interval, first=15.0, **lv)
        leaves(D, tw, "Tip Leaves" + sfx, s, seed=21 + 10 * i, mode="Tip", count=1.0, start=10.0, start_var=25.0,
               **lv)
        leaves(D, br, "Branch Leaves" + sfx, s, seed=22 + 10 * i, interval=interval * 1.6, first=100.0 - outer,
               **lv)
        # Every bough ends in leaves too (bare sticks above the crown read as dead wood)
        leaves(D, ids["boughs"][i], "Bough Tips" + sfx, s, seed=23 + 10 * i, mode="Tip", count=2.0, start=20.0,
               start_var=25.0, **lv)
    if extra:
        extra(D, ids)
    return D, ids


# =============================================================================================
# Species graphs (`L` = measured card lengths per slot, m)
# =============================================================================================

def g_pol(L):
    D = Doc(Sink=0.3, Collision_Height=8.0)
    t = trunk(D, 17.0, 0.16, taper=0.25, flare=0.9, flare_h=0.9, lean=10.0, noise=0.05, rise=0.035,
              sides=(10, 7, 5), segs=(24, 10, 5))
    D.add("Frond", t, "Fronds", 2, Mode="Tip", Count={"v": 28.0, "var": 3.0}, Azimuth="Golden",
          Rotation_Jitter=12.0, Length={"v": 5.0, "var": 0.8}, Length_pct=0.0,
          Start_Angle={"v": 72.0, "var": 38.0}, Gravity={"v": 2.6, "var": 0.4, "curve": [[0, 0.3], [1, 1]]}, Noise=0.04, Radius=0.05,
          Radius_pct=0.0, Radius_By_Length=0.0, Taper=0.85,
          Frond_Width={"v": 2.0, "curve": [[0, 0.08], [0.12, 0.7], [0.5, 1.0], [0.85, 0.7], [1, 0.12]]},
          Frond_Fold=40.0, Frond_Droop=1.3, Material="fronds", Wind_Weight=0.9, Sides=3, Segments=12,
          Mid_Segments=6, Far_Segments=3, Mid_Keep_pct=100.0, Far_Keep_pct=70.0)
    D.add("Frond", t, "Dry Fronds", 3, Mode="Tip", Count={"v": 4.0, "var": 2.0}, Azimuth="Random",
          Length={"v": 4.2, "var": 0.6}, Length_pct=0.0, Start_Angle={"v": 140.0, "var": 15.0},
          Gravity=0.6, Noise=0.05, Radius=0.04, Radius_pct=0.0, Radius_By_Length=0.0, Taper=0.8,
          Frond_Width={"v": 1.4, "curve": [[0, 0.1], [0.2, 0.8], [0.6, 1.0], [1, 0.15]]}, Frond_Fold=55.0,
          Frond_Droop=1.4, Material="fronds_dry", Wind_Weight=0.6, Sides=3, Segments=8, Mid_Segments=4,
          Far_Segments=2, Mid_Keep_pct=60.0, Far_Keep_pct=0.0)
    fruit(D, t, "Coconuts", seed=4, shape="Ovoid", length=0.27, width_pct=85.0, mode="Absolute", count=3.0,
          first=95.0, last=99.0, cluster=5, spread=1.6, stalk=0.25, hang=0.55, sides=9, rings=6, mid=60.0)
    return D.doc


def g_puwak(L):
    D = Doc(Sink=0.25, Collision_Height=6.0)
    t = trunk(D, 12.5, 0.075, taper=0.15, flare=0.25, flare_h=0.4, lean=1.5, noise=0.02, rise=0.01,
              sides=(8, 6, 4), segs=(14, 6, 3))
    cs = D.add("Branch", t, "Crownshaft", 2, Mode="Tip", Count=1.0, Length={"v": 1.3, "var": 0.15},
               Length_pct=0.0, Start_Angle=0.0, Gravity=0.0, Rise=0.0, Noise=0.0, Radius=0.0, Radius_pct=100.0,
               Radius_By_Length=0.0, Taper=0.2, Flare=0.25, Flare_Height=0.6, Material="crownshaft",
               Wind_Weight=0.1, Sides=8, Mid_Sides=6, Far_Sides=4, Segments=3, Mid_Segments=2, Far_Segments=1)
    D.add("Frond", cs, "Fronds", 3, Mode="Tip", Count={"v": 9.0, "var": 1.5}, Azimuth="Golden",
          Length={"v": 2.4, "var": 0.3}, Length_pct=0.0, Start_Angle={"v": 30.0, "var": 22.0},
          Gravity={"v": 3.0, "var": 0.0, "curve": [[0, 0.7], [1, 1]]}, Noise=0.03, Radius=0.025, Radius_pct=0.0, Radius_By_Length=0.0,
          Taper=0.8, Frond_Width={"v": 1.05, "curve": [[0, 0.1], [0.15, 0.85], [0.6, 1.0], [1, 0.5]]},
          Frond_Fold=35.0, Frond_Droop=1.6, Material="fronds", Wind_Weight=0.85, Sides=3, Segments=9,
          Mid_Segments=5, Far_Segments=3, Mid_Keep_pct=100.0, Far_Keep_pct=80.0)
    fruit(D, t, "Nut Bunches", seed=4, shape="Ovoid", length=0.05, width_pct=78.0, mode="Absolute", count=2.0,
          first=97.0, last=99.5, cluster=18, spread=4.0, stalk=0.22, hang=0.75, sides=5, rings=4, mid=30.0)
    return D.doc


def g_na(L):
    """Ironwood: a straight leader through a dense, narrow cone of short drooping limbs."""
    def extra(D, ids):
        tw = ids["twigs"][0]
        leaves(D, tw, "Red Flush", L["flush"], seed=40, mode="Tip", knockout=60.0, material="flush", hang=0.9,
               mid=50.0, far=10.0)
        leaves(D, tw, "Flowers", L["flowers"], seed=41, mode="Tip", knockout=80.0, material="flowers", mid=30.0,
               far=0.0)
        leaves(D, ids["trunk"], "Top", L["leaves"], seed=42, mode="Tip", count=4.0, start=25.0, start_var=20.0)
    D, _ = broadleaf(L, bole=0.0, R=0.32, H=17.0, leader=True, limbs=40.0, limb_first=20.0, limb_pct=30.0,
                     limb_angle=75.0, limb_droop=0.35, crown=[[0, 1.0], [0.3, 0.92], [0.7, 0.55], [1, 0.12]],
                     kink=0.6, boughs=3.0, bough_pct=55.0, branches=5.0, branch_pct=50.0, droop=0.4, twigs=4.0,
                     twig_len=0.6, interval=0.28, hang=0.25, buttress=4, extra=extra)
    return D.doc


def g_kohomba(L):
    """Neem: the trunk forks at ~4 m into ascending crooked limbs under an airy, rounded crown."""
    D, _ = broadleaf(L, bole=4.0, R=0.34, H=14.0, limbs=4.0, limb_angle=30.0, limb_reach=0.85, limb_droop=0.1,
                     boughs=5.0, bough_pct=55.0, branches=8.0, branch_pct=45.0, droop=0.3, twigs=6.0,
                     twig_len=0.7, interval=0.28)
    return D.doc


def g_kumbuk(L):
    """Kumbuk: a tall pale buttressed bole, a few big limbs and long boughs drooping at their ends."""
    D, _ = broadleaf(L, bole=8.0, R=0.6, H=24.0, limbs=4.0, limb_angle=34.0, limb_reach=0.8, limb_droop=0.25,
                     side_limbs=2.5, boughs=6.0, bough_angle=55.0, bough_pct=60.0, branches=7.0, branch_pct=45.0,
                     droop=0.7, twigs=6.0, twig_len=0.8, interval=0.26, hang=0.3, buttress=6, buttress_depth=0.6,
                     flare=0.5, squash=0.9, sink=0.5)
    return D.doc


def g_amba(L):
    """Mango: a short trunk under four heavy limbs and a dense, dark dome of leaf whorls."""
    def extra(D, ids):
        tw = ids["twigs"][0]
        leaves(D, tw, "Young Leaves", L["flush"], seed=40, mode="Tip", knockout=80.0, material="flush", hang=0.95,
               mid=40.0, far=0.0)
        fruit(D, tw, "Mangoes", seed=41, shape="Drupe", length=0.12, width_pct=72.0, mode="Tip", knockout=96.0,
              cluster=2, spread=1.0, stalk=0.3, hang=1.0, sides=7, rings=5, mid=40.0)
    D, _ = broadleaf(L, bole=2.6, R=0.45, H=14.0, limbs=4.0, limb_angle=42.0, limb_reach=0.8, limb_droop=0.18,
                     side_limbs=1.5, boughs=6.0, bough_angle=50.0, bough_pct=55.0, branches=8.0, branch_pct=45.0,
                     droop=0.3, twigs=6.0, twig_len=0.7, interval=0.24, hang=0.1, spread=0.6, sky=0.45,
                     crown=round_crown(), extra=extra)
    return D.doc


def g_del(L):
    """Breadfruit: a leader with stout, upturned boughs ending in rosettes of huge lobed leaves."""
    def extra(D, ids):
        tw, br = ids["twigs"][0], ids["branches"][0]
        leaves(D, tw, "Leaf Rosettes", L["leaves"], seed=40, mode="Tip", count=2.0, start=25.0, start_var=25.0,
               spread=0.7)
        cap(D, br, 41)
        fruit(D, tw, "Breadfruit", seed=42, shape="Sphere", length=0.2, width_pct=92.0, mode="Tip", knockout=93.0,
              stalk=0.12, hang=0.8, sides=10, rings=7, mid=50.0, far=0.0)
    D, _ = broadleaf(L, bole=0.0, R=0.36, H=15.0, leader=True, limbs=14.0, limb_first=25.0, limb_pct=38.0,
                     limb_angle=55.0, limb_droop=0.05, crown=[[0, 0.85], [0.3, 1.0], [0.75, 0.7], [1, 0.3]],
                     kink=1.0, boughs=3.0, bough_angle=40.0, bough_pct=50.0, branches=4.0, branch_pct=40.0,
                     droop=0.05, bough_rise=0.06, twigs=3.0, twig_len=0.6, twig_angle=40.0, interval=0.45,
                     outer=50.0, extra=extra)
    return D.doc


def g_mara(L):
    """Rain tree: a massive short trunk, long sinuous limbs arching out to an umbrella twice as wide as tall."""
    def extra(D, ids):
        leaves(D, ids["twigs"][0], "Flowers", L["flowers"], seed=40, mode="Tip", knockout=45.0, material="flowers",
               mid=50.0, far=15.0, orientation="Upright")
    D, _ = broadleaf(L, bole=3.0, R=0.75, H=18.0, limbs=5.0, limb_angle=55.0, limb_reach=1.15, limb_droop=0.4,
                     kink=1.6, side_limbs=1.5, boughs=5.0, bough_angle=50.0, bough_pct=55.0, branches=7.0,
                     branch_pct=45.0, droop=0.35, bough_rise=0.08, twigs=6.0, twig_len=0.8, interval=0.28,
                     crown=[[0, 0.8], [0.5, 1.0], [1, 0.6]], flare=0.5, buttress=6, buttress_depth=0.45, sink=0.5,
                     extra=extra)
    return D.doc


def g_ehela(L):
    """Golden shower: a short crooked trunk, an open crown hung with long yellow racemes and black pods."""
    def extra(D, ids):
        tw, br = ids["twigs"][0], ids["branches"][0]
        f = L["flowers"]
        leaves(D, tw, "Raceme Tips", f, seed=40, mode="Tip", count=3.0, material="flowers", hang=1.0, spread=0.3,
               mid=60.0, far=30.0, var=0.25)
        leaves(D, tw, "Racemes", f, seed=41, interval=0.2, first=15.0, material="flowers", hang=1.0, spread=0.25,
               mid=60.0, far=30.0, var=0.25)
        leaves(D, br, "Branch Racemes", f, seed=42, interval=0.5, first=45.0, material="flowers", hang=1.0,
               spread=0.25, mid=60.0, far=30.0, var=0.25)
        fruit(D, br, "Pods", seed=43, shape="Pod", length=0.45, width_pct=4.5, mode="Interval", interval=1.2,
              first=40.0, knockout=55.0, stalk=0.04, hang=1.0, bend=0.25, sides=5, rings=8, mid=40.0)
    D, _ = broadleaf(L, bole=3.2, R=0.26, H=11.0, limbs=3.0, limb_angle=30.0, limb_reach=0.9, limb_droop=0.12,
                     kink=1.8, side_limbs=1.0, boughs=5.0, bough_pct=55.0, branches=7.0, branch_pct=45.0, droop=0.3,
                     bough_rise=0.06,
                     twigs=5.0, twig_len=0.6, interval=0.32, lean=6.0, extra=extra)
    return D.doc


def g_kaha_mara(L):
    """Yellow-flame tree: a forked dark trunk under a broad umbrella of fine leaves and upright panicles."""
    def extra(D, ids):
        tw, br = ids["twigs"][0], ids["branches"][0]
        f = L["flowers"]
        leaves(D, br, "Branch Panicles", f, seed=40, interval=0.6, first=50.0, material="flowers",
               orientation="Upright", spread=0.3, mid=60.0, far=30.0)
        leaves(D, tw, "Panicles", f, seed=41, mode="Tip", material="flowers", orientation="Upright", spread=0.3,
               mid=60.0, far=30.0)
        fruit(D, tw, "Pods", seed=42, shape="Flat Pod", length=0.08, width_pct=28.0, mode="Tip", knockout=96.0,
              cluster=3, spread=1.2, stalk=0.05, hang=0.9, sides=6, rings=5, mid=30.0)
    D, _ = broadleaf(L, bole=3.8, R=0.42, H=15.0, limbs=3.0, limb_angle=36.0, limb_reach=0.9, limb_droop=0.12,
                     side_limbs=1.5, boughs=6.0, bough_angle=55.0, bough_pct=55.0, branches=8.0, branch_pct=45.0,
                     droop=0.3, twigs=6.0, twig_len=0.7, interval=0.3, crown=[[0, 0.85], [0.5, 1.0], [1, 0.55]],
                     extra=extra)
    return D.doc


def g_tabebuia(L):
    """Pink tabebuia: a forked trunk, a loose rounded crown, pink trumpets along and at the ends of the twigs."""
    def extra(D, ids):
        tw, br = ids["twigs"][0], ids["branches"][0]
        f = L["flowers"]
        leaves(D, tw, "Flowers", f, seed=40, interval=0.24, first=20.0, material="flowers", mid=60.0, far=40.0,
               spread=0.7)
        leaves(D, br, "Branch Flowers", f, seed=41, interval=0.5, first=40.0, material="flowers", mid=50.0,
               far=30.0, spread=0.7)
        leaves(D, tw, "Tip Flowers", f, seed=42, mode="Tip", count=2.0, material="flowers", mid=70.0, far=40.0,
               start=20.0)
    D, _ = broadleaf(L, bole=4.0, R=0.36, H=15.0, limbs=4.0, limb_angle=33.0, limb_reach=0.85, limb_droop=0.12,
                     boughs=5.0, bough_pct=55.0, branches=7.0, branch_pct=45.0, droop=0.25, twigs=5.0, twig_len=0.6,
                     interval=0.36, extra=extra)
    return D.doc


def g_asoka(L):
    """Asoka: a small, dense tree; drooping leaves, limp pink young leaves, orange-red flower heads on the wood."""
    def extra(D, ids):
        tw, bo = ids["twigs"][0], ids["boughs"][0]
        leaves(D, tw, "Young Leaves", L["flush"], seed=40, mode="Tip", knockout=70.0, material="flush", hang=1.0,
               mid=40.0, far=0.0)
        leaves(D, bo, "Flower Heads", L["flowers"], seed=41, interval=0.6, first=15.0, material="flowers", mid=60.0,
               far=20.0, spread=0.8)
        leaves(D, ids["limbs"], "Limb Flowers", L["flowers"], seed=42, interval=0.9, first=30.0, material="flowers",
               mid=40.0, far=0.0)
    D, _ = broadleaf(L, bole=2.0, R=0.2, H=8.0, limbs=4.0, limb_angle=22.0, limb_reach=0.95, limb_droop=0.05,
                     side_limbs=1.5, boughs=6.0, bough_angle=45.0, bough_pct=55.0, branches=7.0, branch_pct=50.0,
                     droop=0.35, bough_rise=0.08, twigs=5.0, twig_len=0.55, interval=0.24, hang=0.45,
                     crown=[[0, 0.7], [0.4, 1.0], [1, 0.5]], buttress=3,
                     extra=extra)
    return D.doc


# =============================================================================================
# Species table
# =============================================================================================

def stock(key, tint):
    return {"source": "stock", "set": STOCK_BARK[key], "kind": "bark", "tint": tint, "color": [1.0, 1.0, 1.0]}


def leaf_slot(fn):
    return ("leaf", fn)


def fruit_slot(kind, seed):
    return ("fruit", lambda: pp.fruit_texture(kind, 256, seed))


def bark_slot(fn):
    return ("bark", fn)


TREES = [
    dict(name="sl_pol", label="Pol (coconut palm)", graph=g_pol, wind=PALM_WIND,
         slots={"bark": bark_slot(lambda: pp.palm_bark("#8a8476", "#56504a", 18, (256, 1024), 112,
                                                       lichen="#a8a890")),
                "fronds": leaf_slot(frond_coconut), "fronds_dry": leaf_slot(frond_coconut_dry),
                "fruit": fruit_slot("coconut", 114)}),
    dict(name="sl_puwak", label="Puwak (areca palm)", graph=g_puwak, wind=PALM_WIND,
         slots={"bark": bark_slot(lambda: pp.palm_bark("#7e8670", "#e4e2d6", 16, (128, 1024), 122, ring_w=0.05,
                                                       crack=0.05, band="#dcdccc")),
                "crownshaft": bark_slot(lambda: pp.smooth_bark("#5e8a3a", "#a8c070", (128, 512), 123)),
                "fronds": leaf_slot(frond_areca), "fruit": fruit_slot("areca", 124)}),
    dict(name="sl_na", label="Na (ironwood)", graph=g_na, bark=stock("poplar", "#a88878"),
         slots={"leaves": leaf_slot(atlas_na), "flush": leaf_slot(atlas_na_flush),
                "flowers": leaf_slot(atlas_na_flowers)}),
    dict(name="sl_kohomba", label="Kohomba (neem)", graph=g_kohomba, bark=stock("oak", "#7a6a5c"),
         slots={"leaves": leaf_slot(atlas_kohomba)}),
    dict(name="sl_kumbuk", label="Kumbuk (Terminalia arjuna)", graph=g_kumbuk, bark=stock("beech", "#f2ece0"),
         slots={"leaves": leaf_slot(atlas_kumbuk)}),
    dict(name="sl_amba", label="Amba (mango)", graph=g_amba, bark=stock("oak", "#6a5e56"),
         slots={"leaves": leaf_slot(atlas_amba), "flush": leaf_slot(atlas_amba_flush),
                "fruit": fruit_slot("mango", 43)}),
    dict(name="sl_del", label="Del (breadfruit)", graph=g_del, bark=stock("beech", "#b8ab98"),
         slots={"leaves": leaf_slot(atlas_del), "fruit": fruit_slot("breadfruit", 52)}),
    dict(name="sl_mara", label="Pare mara (rain tree)", graph=g_mara, bark=stock("oak", "#7a6e66"),
         slots={"leaves": leaf_slot(atlas_rain_tree), "flowers": leaf_slot(atlas_rain_tree_flowers)}),
    dict(name="sl_ehela", label="Ehela (golden shower)", graph=g_ehela, bark=stock("beech", "#a49a8a"),
         slots={"leaves": leaf_slot(atlas_ehela), "flowers": leaf_slot(atlas_ehela_flowers),
                "fruit": fruit_slot("cassia_pod", 73)}),
    dict(name="sl_kaha_mara", label="Yellow-flame tree", graph=g_kaha_mara, bark=stock("oak", "#6e625a"),
         slots={"leaves": leaf_slot(atlas_peltophorum), "flowers": leaf_slot(atlas_peltophorum_flowers),
                "fruit": fruit_slot("flat_pod", 83)}),
    dict(name="sl_tabebuia", label="Pink tabebuia", graph=g_tabebuia, bark=stock("oak", "#9a948c"),
         slots={"leaves": leaf_slot(atlas_tabebuia), "flowers": leaf_slot(atlas_tabebuia_flowers)}),
    dict(name="sl_asoka", label="Asoka", graph=g_asoka, bark=stock("beech", "#6e625a"),
         slots={"leaves": leaf_slot(atlas_asoka), "flush": leaf_slot(atlas_asoka_flush),
                "flowers": leaf_slot(atlas_asoka_flowers)}),
]


def _stable_ids(doc):
    """Generator ids from their order (the files stay the same when the example is rebuilt)."""
    ids = {g["id"]: f"g{i:02d}" for i, g in enumerate(doc["generators"])}
    for g in doc["generators"]:
        g["id"] = ids[g["id"]]
        if g.get("parent"):
            g["parent"] = ids[g["parent"]]


def render_slot(kind, fn):
    """(images, metres per pixel or None) of a slot's texture function."""
    out = fn()
    if isinstance(out[0], tuple):               # atlas: ((colour, opacity, normal), metres per pixel)
        return out
    return out, None


def make_tree(project_dir, spec, variants=3, seed=7):
    """Render the textures, import them, build the document; returns the tree (not yet built)."""
    name = spec["name"]
    mats, lengths = {}, {}
    old = os.path.join(project_dir, "assets", *materials.IMPORT_DIR, name)
    if os.path.isdir(old):
        shutil.rmtree(old)                      # textures of slots the tree no longer has
    with tempfile.TemporaryDirectory() as tmp:
        for slot, (kind, fn) in spec["slots"].items():
            imgs, mpp = render_slot(kind, fn)
            files = pp.save(imgs, tmp, slot)
            s = materials.import_images(project_dir, name, slot, files, kind)
            if kind == "leaf":
                s["alphaRef"] = 110
                if mpp is not None:
                    s["cards"] = materials.measure_cards(imgs[1])
                    ls = pp.card_lengths(s["cards"], mpp, imgs[1].size)
                    lengths[slot] = round(float(np.average(ls, weights=[c["area"] for c in s["cards"]])), 3)
                    if len(s["cards"]) < 2:
                        print(f"    warning: {name}/{slot}: only {len(s['cards'])} card(s) measured")
            mats[slot] = s
    if spec.get("bark"):
        mats["bark"] = dict(spec["bark"])
    doc = spec["graph"](lengths)
    tree = {"name": name, "label": spec["label"], "species": "oak", "variants": variants, "seed": seed,
            "uid": "sl" + format(sum(map(ord, name)) * 7919 % 65536, "04x"), "generator": library.GENERATOR_VERSION,
            "format": graph.FORMAT, "generators": doc["generators"], "forces": [],
            "materials": {k: mats[k] for k in sorted(mats, key=lambda k: (k != "bark", k))}}
    if spec.get("wind"):
        tree["wind"] = dict(spec["wind"])
    _stable_ids(tree)
    return tree


def build_all(project_dir, only=None, progress=print):
    """Render, save and build every tree into the project; returns {name: forest items}."""
    out = {}
    for spec in TREES:
        if only and spec["name"] not in only:
            continue
        tree = make_tree(project_dir, spec)
        out[spec["name"]] = library.build_tree(project_dir, tree)
        if progress:
            progress(f"    {spec['name']}: {spec['label']}, {len(out[spec['name']])} variants")
    return out
