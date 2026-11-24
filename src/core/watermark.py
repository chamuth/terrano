"""
Terrano's marks in exported levels.

Hidden: a signature in the lowest bit of the .ter / heightmap PNG heights (`embed_heights`,
`detect_heights`). Every height sample carries one bit of a 128-bit payload (magic, Terrano version,
a fingerprint of the terrain, CRC), XORed with a keyed pseudo-random stream; each payload bit is
spread over ~n^2/128 samples all over the map, so a majority vote reads it back even after much of
the terrain has been repainted in the World Editor. Setting a bit moves a sample by at most one
quantisation step (maxHeight / 65535: a few millimetres), towards the true height where it can.
Plus generator tags (`TAG`, `png_info`) in info.json, mission objects and image metadata.

Visible (Create BeamNG Level, `Credit Terrano`): `stamp_credit` paints a faint "MADE WITH TERRANO"
into a corner of the terrain base colour map, and `CREDIT_LINE` goes at the end of the description.

`python -m src.core.watermark <level folder | .ter | .png>` checks a level for the signature.
"""
import hashlib
import struct
import sys
import zlib

import numpy as np

from src.version import __version__, REPO_URL

MAGIC = b"TRNO"
PAYLOAD_BYTES = 16
PAYLOAD_BITS = PAYLOAD_BYTES * 8
KEY = 0x7E5A_A0C3                     # keystream seed (fixed: anyone with Terrano can check a level)
MIN_AGREEMENT = 0.6                   # mean vote share of a genuine signature (random terrain: 0.5)

TAG = {"generator": "Terrano", "version": __version__, "url": REPO_URL}
CREDIT_LINE = f"Made with Terrano ({REPO_URL})"
CREDIT_TEXT = ("MADE WITH", "TERRANO")


def _version_bytes():
    parts = [int(p) if p.isdigit() else 0 for p in __version__.split(".")[:3]]
    return bytes((parts + [0, 0, 0])[:3])


def payload(fingerprint):
    """16 bytes: magic, version (3), flags (1), terrain fingerprint (6), CRC-16 of the rest (2)."""
    body = MAGIC + _version_bytes() + b"\x00" + bytes(fingerprint[:6]).ljust(6, b"\x00")
    return body + struct.pack("<H", zlib.crc32(body) & 0xFFFF)


def _streams(n):
    """(payload bit index, key bit) per sample of an n x n grid."""
    rng = np.random.default_rng([KEY, int(n)])
    idx = rng.integers(0, PAYLOAD_BITS, size=n * n, dtype=np.int16)
    key = rng.integers(0, 2, size=n * n, dtype=np.uint8)
    return idx.reshape(n, n), key.reshape(n, n)


def embed_heights(values):
    """
    values: float array of heights in quantisation steps (what np.rint would turn into the u16 .ter
    values). Returns the u16 heights carrying the signature: each sample rounds to the neighbour with
    the wanted lowest bit (the nearer one when it has it, else the one on the other side of the value).
    """
    v = np.asarray(values, np.float64)
    n = v.shape[0]
    q = np.clip(np.rint(v), 0, 65535)
    fp = hashlib.sha1(q.astype("<u2").tobytes()).digest()
    bits = np.unpackbits(np.frombuffer(payload(fp), np.uint8))
    idx, key = _streams(n)
    want = bits[idx] ^ key
    wrong = (q.astype(np.int64) & 1) != want
    step = np.where(v >= q, 1.0, -1.0)
    out = np.where(wrong, q + step, q)
    out = np.where(out > 65535, q - 1, np.where(out < 0, q + 1, out))
    return out.astype("<u2")


def detect_heights(heights_u16):
    """
    Reads the signature back. Returns a dict: found (magic and CRC match), version ("0.2.0"),
    fingerprint (hex), agreement (mean vote share of the winning bits: ~1 on an untouched export,
    0.5 on terrain without a signature).
    """
    h = np.asarray(heights_u16)
    n = h.shape[0]
    if h.ndim != 2 or h.shape[1] != n or n < 32:
        return {"found": False, "agreement": 0.0}
    idx, key = _streams(n)
    obs = ((h.astype(np.int64) & 1).astype(np.uint8) ^ key).ravel()
    ones = np.bincount(idx.ravel(), weights=obs, minlength=PAYLOAD_BITS)
    total = np.bincount(idx.ravel(), minlength=PAYLOAD_BITS).astype(np.float64)
    share = ones / np.maximum(total, 1)
    bits = (share > 0.5).astype(np.uint8)
    agreement = float(np.mean(np.maximum(share, 1 - share)))
    data = np.packbits(bits).tobytes()
    body, crc = data[:14], struct.unpack("<H", data[14:16])[0]
    found = data[:4] == MAGIC and (zlib.crc32(body) & 0xFFFF) == crc and agreement >= MIN_AGREEMENT
    out = {"found": bool(found), "agreement": round(agreement, 4)}
    if found:
        out["version"] = ".".join(str(b) for b in data[4:7])
        out["fingerprint"] = data[8:14].hex()
    return out


def png_info(extra=None):
    """PNG text chunks naming Terrano (Pillow PngInfo), for the images an export writes."""
    from PIL.PngImagePlugin import PngInfo
    info = PngInfo()
    info.add_text("Software", f"Terrano {__version__}")
    info.add_text("Comment", f"Made with Terrano {__version__} ({REPO_URL})")
    for k, v in (extra or {}).items():
        info.add_text(k, str(v))
    return info


def jpeg_comment():
    return f"Made with Terrano {__version__} ({REPO_URL})".encode("ascii")


# ---------------------------------------------------------------------------
# Visible credit on the base colour map
# ---------------------------------------------------------------------------

CREDIT_WIDTH = 0.1           # of the map's width
CREDIT_MIN_M, CREDIT_MAX_M = 40.0, 220.0
CREDIT_INSET = 0.04          # from the map edge, of its width
CREDIT_DARKEN = 0.22         # colour x (1 - this) inside the letters


def _credit_mask(w_px):
    """L image of the credit text, w_px wide (two lines: small 'MADE WITH', large 'TERRANO')."""
    from PIL import Image, ImageDraw, ImageFont
    big = max(8, int(w_px / 4.6))
    small = max(6, int(big * 0.42))
    f_big, f_small = ImageFont.load_default(size=big), ImageFont.load_default(size=small)
    tmp = ImageDraw.Draw(Image.new("L", (1, 1)))
    b1 = tmp.textbbox((0, 0), CREDIT_TEXT[0], font=f_small)
    b2 = tmp.textbbox((0, 0), CREDIT_TEXT[1], font=f_big)
    w = max(b1[2] - b1[0], b2[2] - b2[0]) + 4
    gap = small // 3
    h = (b1[3] - b1[1]) + gap + (b2[3] - b2[1]) + 4
    img = Image.new("L", (w, h), 0)
    d = ImageDraw.Draw(img)
    d.text((2 - b1[0], 2 - b1[1]), CREDIT_TEXT[0], fill=255, font=f_small, stroke_width=max(1, small // 14),
           stroke_fill=255)
    d.text((2 - b2[0], 2 + (b1[3] - b1[1]) + gap - b2[1]), CREDIT_TEXT[1], fill=255, font=f_big,
           stroke_width=max(1, big // 16), stroke_fill=255)
    return img.resize((w_px, max(1, round(h * w_px / w))), Image.LANCZOS)


def stamp_credit(base, terrain_size, keep_out=None):
    """
    Paint the credit faintly (darkened ground) into a corner of a base colour map (PIL RGB, as
    written for BeamNG: row 0 = north, so it reads with north up). keep_out: optional bool array
    (any resolution, same orientation) of pixels left alone (paved ground): the corner with the least
    of it is used. Returns (image, (x0, y0, x1, y1) box in pixels).
    """
    from PIL import Image
    px = base.size[0]
    m_per_px = float(terrain_size) / max(px - 1, 1)
    w_m = float(np.clip(CREDIT_WIDTH * terrain_size, CREDIT_MIN_M, CREDIT_MAX_M))
    w_px = int(round(min(w_m / m_per_px, px * 0.4)))
    if w_px < 32:                 # too few pixels to read
        return base, None
    mask = np.asarray(_credit_mask(w_px), np.float32) / 255.0
    h_px = mask.shape[0]
    inset = int(round(CREDIT_INSET * px))
    corners = [(inset, px - inset - h_px), (px - inset - w_px, px - inset - h_px),
               (inset, inset), (px - inset - w_px, inset)]          # SW, SE, NW, NE (row 0 = north)
    keep = None
    if keep_out is not None:
        k = Image.fromarray(np.asarray(keep_out, np.uint8) * 255).resize((px, px), Image.BOX)
        keep = np.asarray(k, np.float32) / 255.0
    if keep is not None:
        x0, y0 = min(corners, key=lambda c: float(keep[c[1]:c[1] + h_px, c[0]:c[0] + w_px].sum()))
    else:
        x0, y0 = corners[0]
    rgb = np.asarray(base.convert("RGB"), np.float32).copy()
    a = mask * CREDIT_DARKEN
    if keep is not None:
        a = a * (1.0 - np.clip(keep[y0:y0 + h_px, x0:x0 + w_px] * 2.0, 0, 1))
    region = rgb[y0:y0 + h_px, x0:x0 + w_px]
    region *= (1.0 - a)[..., None]
    out = Image.fromarray(np.clip(rgb, 0, 255).round().astype(np.uint8), "RGB")
    return out, (x0, y0, x0 + w_px, y0 + h_px)


# ---------------------------------------------------------------------------
# Checking a level
# ---------------------------------------------------------------------------

def check_path(path):
    """Signature report for a level folder (its .ter files), a .ter or a 16-bit heightmap PNG."""
    import glob
    import os
    from src.exporters.beamng import read_ter
    files = sorted(glob.glob(os.path.join(path, "*.ter"))) if os.path.isdir(path) else [path]
    out = {}
    for f in files:
        try:
            if f.lower().endswith(".ter"):
                h = read_ter(f)["heights"]
            else:
                from PIL import Image
                h = np.asarray(Image.open(f)).astype(np.uint16)
            out[f] = detect_heights(h)
        except Exception as e:          # report, keep checking the others
            out[f] = {"found": False, "error": str(e)}
    return out


def main(argv):
    if not argv:
        print("usage: python -m src.core.watermark <level folder | .ter | heightmap .png> ...")
        return 2
    found = False
    for p in argv:
        report = check_path(p)
        if not report:
            print(f"{p}: no .ter files")
        for f, r in report.items():
            if r.get("found"):
                found = True
                print(f"{f}: made with Terrano {r['version']} (terrain {r['fingerprint']}, "
                      f"{r['agreement']:.0%} of the signature intact)")
            else:
                print(f"{f}: no Terrano signature" + (f" ({r['error']})" if r.get("error") else
                                                       f" (agreement {r['agreement']:.0%})"))
    return 0 if found else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
