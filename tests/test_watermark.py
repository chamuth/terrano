import json
import os
import shutil
import tempfile
import unittest

import numpy as np
from PIL import Image

from src.core import watermark as wm


def terrain(n=256, seed=1):
    rng = np.random.default_rng(seed)
    x = np.linspace(0, 6, n)
    hm = 40 * np.sin(x)[None, :] * np.cos(x)[:, None] + rng.normal(0, 0.3, (n, n))
    return (hm - hm.min()) / (np.ptp(hm) * 1.02) * 65535.0      # in quantisation steps


class TestHeightSignature(unittest.TestCase):
    def test_round_trip_and_error(self):
        v = terrain()
        h = wm.embed_heights(v)
        self.assertEqual(h.dtype, np.dtype("<u2"))
        self.assertLessEqual(float(np.abs(h - v).max()), 1.0 + 1e-9, "at most one step from the true height")
        r = wm.detect_heights(h)
        self.assertTrue(r["found"], r)
        self.assertEqual(r["version"], wm.__version__)
        self.assertGreater(r["agreement"], 0.99)

    def test_survives_repainting_most_of_the_map(self):
        h = wm.embed_heights(terrain()).astype(np.int64)
        rng = np.random.default_rng(5)
        h[:180, :] = rng.integers(0, 65535, (180, h.shape[1]))     # 70% of the map edited
        r = wm.detect_heights(h.astype(np.uint16))
        self.assertTrue(r["found"], r)

    def test_plain_terrain_has_none(self):
        plain = np.clip(np.rint(terrain()), 0, 65535).astype(np.uint16)
        r = wm.detect_heights(plain)
        self.assertFalse(r["found"])
        self.assertLess(r["agreement"], 0.56)

    def test_clipped_ends(self):
        v = np.zeros((64, 64))
        v[:, 32:] = 65535.0
        h = wm.embed_heights(v)
        self.assertTrue(wm.detect_heights(h)["found"])
        self.assertLessEqual(int(h[:, 32:].min()), 65535)


class TestExportMarks(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.dir, "main", "MissionGroup"))
        with open(os.path.join(self.dir, "info.json"), "w") as f:
            f.write("{}")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_export_level_signs_terrain_and_tags(self):
        from src.exporters import beamng
        hm = (terrain(129) / 65535.0 * 80.0).astype(np.float32)
        ok, msg, _ = beamng.export_level(self.dir, hm, 1000.0, options=beamng.BeamNGExportOptions(resolution=256))
        self.assertTrue(ok, msg)
        report = wm.check_path(self.dir)
        self.assertTrue(report and all(r["found"] for r in report.values()), report)
        png = Image.open(os.path.join(self.dir, "terrano.terrainheightmap.png"))
        self.assertTrue(png.text.get("Software", "").startswith("Terrano"))
        self.assertTrue(wm.detect_heights(np.asarray(png).astype(np.uint16))["found"])
        mg = os.path.join(self.dir, "main", "MissionGroup")
        with open(os.path.join(mg, "items.level.json"), encoding="utf-8") as f:
            group = [json.loads(l) for l in f if l.strip()]
        self.assertEqual(group[0]["generator"], f"Terrano {wm.__version__}")
        with open(os.path.join(mg, "terrano", "items.level.json"), encoding="utf-8") as f:
            block = [json.loads(l) for l in f if l.strip()][0]
        self.assertEqual(block["class"], "TerrainBlock")
        self.assertIn("generator", block)
        import contextlib, io
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(wm.main([self.dir]), 0)


class TestCredit(unittest.TestCase):
    def test_stamp_darkens_a_corner_off_paved_ground(self):
        base = Image.new("RGB", (1024, 1024), (120, 130, 90))
        keep = np.zeros((512, 512), bool)
        keep[256:, :256] = True                     # south-west quarter paved (row 0 = north)
        out, box = wm.stamp_credit(base, 2048.0, keep)
        self.assertIsNotNone(box)
        x0, y0, x1, y1 = box
        self.assertGreater(x0, 512, "a corner without paving (south-east)")
        self.assertGreater(y0, 512)
        a = np.asarray(out, float)
        region = a[y0:y1, x0:x1]
        region = region[..., 0]
        self.assertLess(region.min(), 120 * 0.8 + 1)                # letters darkened
        self.assertGreater(region.min(), 120 * 0.7)                 # but faint
        rest = a.copy()
        rest[y0:y1, x0:x1] = 120
        self.assertEqual(float(np.abs(rest[..., 0] - 120).max()), 0.0, "only the credit box changes")
        self.assertLess((region < 119).mean(), 0.6, "letters, not a filled box")

    def test_too_small_map_has_no_stamp(self):
        out, box = wm.stamp_credit(Image.new("RGB", (64, 64)), 100.0)
        self.assertIsNone(box)


if __name__ == "__main__":
    unittest.main()
