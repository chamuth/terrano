"""
Measure the leaf-spray cards of each species' leaf atlas from its opacity map (needs the game install):

    python -m src.trees.make_cards [--debug out_dir]

Each spray is a connected blob of opacity. Its card is the blob's oriented bounding box along its
principal axis; the stem end is the thinner end (sprays carry their leaves away from the stem).
"""
import io
import json
import os
import sys

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage

from src.trees.species import SPECIES, TEX_ROOT, CARDS_FILE

WORK = 512          # analysis size (long side)
MIN_AREA = 0.004    # blobs smaller than this share of the atlas are dropped (crumbs, single leaves)
# Cards (by index, largest first) whose stem the thinnest-end rule gets wrong: wide sprays whose
# trunk leaves at the bottom, and blobs of two sprays touching. Checked with --debug.
STEM_OVERRIDES = {"juniper": {0: "bottom"}, "scots_pine": {0: "bottom", 3: "skip"}, "fir": {1: "bottom"}}


def _load(vfs, prefix, kind):
    path = (TEX_ROOT + prefix + kind).lstrip("/").lower()
    for ext in (".dds", ".png"):
        try:
            return Image.open(io.BytesIO(vfs.read(path.rsplit(".", 1)[0] + ext)))
        except Exception:
            continue
    return None


def measure(opacity, overrides=None):
    """Cards of an opacity image (PIL), as in species.cards(); overrides {index: "bottom"}."""
    img = opacity.convert("L")
    w0, h0 = img.size
    s = WORK / max(w0, h0)
    img = img.resize((max(1, round(w0 * s)), max(1, round(h0 * s))), Image.BILINEAR)
    a = np.asarray(img, np.float32) / 255.0
    h, w = a.shape
    solid = a > 0.35
    blobs, n = ndimage.label(ndimage.binary_dilation(solid, iterations=3))
    found = []
    for i in range(1, n + 1):
        ys, xs = np.nonzero(solid & (blobs == i))
        if len(xs) >= MIN_AREA * w * h:
            found.append((xs, ys))
    found.sort(key=lambda b: -len(b[0]))
    out = []
    for k, (xs, ys) in enumerate(found):
        p = np.column_stack([xs + 0.5, ys + 0.5]).astype(np.float64)
        c = p.mean(0)
        cov = np.cov((p - c).T)
        evals, evecs = np.linalg.eigh(cov)
        major = evecs[:, 1]
        up = np.array([0.0, -1.0])           # image y runs down
        # Stem: the thinnest end among both ends of the principal axis and the bottom (sprays are
        # mostly drawn stem down, so the bottom is preferred)
        best = None
        rule = (overrides or {}).get(k)
        if rule == "skip":              # bare twigs in a leaf atlas
            continue
        forced = rule == "bottom"
        for d, bias in ((up, 0.6),) if forced else ((up, 0.6), (major, 1.0), (-major, 1.0)):
            t = (p - c) @ d
            span = max(t.max() - t.min(), 1.0)
            score = np.count_nonzero(t < t.min() + 0.08 * span) * bias
            if best is None or score < best[0]:
                best = (score, d)
        ax = best[1]
        t = (p - c) @ ax
        tmin, tmax = t.min(), t.max()
        span = max(tmax - tmin, 1.0)
        perp = np.array([-ax[1], ax[0]])
        sv = (p - c) @ perp
        smin, smax = sv.min(), sv.max()
        stem_s = sv[t < tmin + 0.06 * span].mean()
        pad = 1.5
        tmin, tmax, smin, smax = tmin - pad, tmax + pad, smin - pad, smax + pad
        corners = [c + ax * tmin + perp * smin, c + ax * tmin + perp * smax,
                   c + ax * tmax + perp * smax, c + ax * tmax + perp * smin]
        quad = [[float(np.clip(q[0] / w, 0, 1)), float(np.clip(q[1] / h, 0, 1))] for q in corners]
        # Lengths in texel units of the full image (non-square atlases keep their aspect)
        length = (tmax - tmin)
        width = (smax - smin)
        out.append({"quad": [[round(x, 4) for x in q] for q in quad],
                    "aspect": round(float(width / length), 4),
                    "stem": round(float(np.clip((stem_s - smin) / width, 0.05, 0.95)), 4),
                    "area": round(float(len(xs) / (w * h)), 5), "blob": k})
    return out


def debug_image(opacity, card_list, path):
    img = opacity.convert("L").convert("RGB")
    img.thumbnail((1024, 1024))
    d = ImageDraw.Draw(img)
    W, H = img.size
    for cd in card_list:
        q = [(u * W, v * H) for u, v in cd["quad"]]
        d.polygon(q, outline=(255, 0, 255))
        b = (q[0][0] + (q[1][0] - q[0][0]) * cd["stem"], q[0][1] + (q[1][1] - q[0][1]) * cd["stem"])
        d.ellipse([b[0] - 5, b[1] - 5, b[0] + 5, b[1] + 5], fill=(0, 255, 0))
    img.save(path)


def main(argv):
    from src.assets.install import find_install
    from src.assets.vfs import AssetVFS, discover_sources
    debug = argv[argv.index("--debug") + 1] if "--debug" in argv else None
    vfs = AssetVFS(discover_sources(find_install()))
    from src.assets.catalog import AssetCatalog
    AssetCatalog(vfs).scan()
    result = {}
    for key, sp in SPECIES.items():
        op = _load(vfs, sp.leaves, "_o.data.dds")
        if op is None:
            print(f"{key}: no opacity map for {sp.leaves}")
            continue
        result[key] = measure(op, STEM_OVERRIDES.get(key))
        print(f"{key}: {len(result[key])} cards")
        if debug:
            os.makedirs(debug, exist_ok=True)
            debug_image(op, result[key], os.path.join(debug, f"{key}.png"))
    with open(CARDS_FILE, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=1)
    print("wrote", CARDS_FILE)


if __name__ == "__main__":
    main(sys.argv[1:])
