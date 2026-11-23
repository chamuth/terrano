import os
import unittest

os.environ.setdefault("TERRANO_NO_CUDA", "1")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

app = QApplication.instance() or QApplication([])

from src.core.terrain_data import TerrainData  # noqa: E402
from src.ui.heightmap_viewport import HeightmapViewport  # noqa: E402


class TestHeightmapViewportColours(unittest.TestCase):
    def test_colour_preview_uses_its_own_image(self):
        # A VisPy Image that has shown one-channel data keeps drawing RGB through its grey colormap,
        # so Ground Cover's colour preview showed in greys in the 2D view
        vp = HeightmapViewport(TerrainData(size=64, scale=1000.0))
        self.assertIs(vp.shown_image, vp.image)
        rgb = np.zeros((32, 32, 3), np.float32)
        rgb[..., 0] = 1.0
        vp.set_mask(rgb)
        self.assertIs(vp.shown_image, vp.image_rgb)
        self.assertFalse(vp.image.visible)
        self.assertEqual(vp.shown_image._data.shape[:2], (32, 32))
        vp.set_mask(np.ones((64, 64), np.float32))       # a mask: grey image again
        self.assertIs(vp.shown_image, vp.image)
        vp.set_mask(None)                                 # the heightmap
        self.assertIs(vp.shown_image, vp.image)
        self.assertFalse(vp.image_rgb.visible)


if __name__ == "__main__":
    unittest.main()
