import os
import unittest

os.environ.setdefault("TERRANO_NO_CUDA", "1")

import numpy as np  # noqa: E402

from src.core.backend import to_cpu  # noqa: E402
from src.filters.terrain_filters import DistortByNoiseFilter  # noqa: E402


def mean_displacement(noise_type, size, terrain_size=2000.0):
    f = DistortByNoiseFilter(noise_type, 40.0, 150.0, 3, 42)
    dx, dy = f._generate_displacement_field(size, terrain_size)
    return float(np.hypot(np.asarray(to_cpu(dx)), np.asarray(to_cpu(dy))).mean())


class TestDistortByNoise(unittest.TestCase):
    def test_curl_moves_as_far_as_perlin(self):
        # Curl used raw per-pixel gradients, ~30x weaker than Perlin at the same Distort Amplitude
        perlin = mean_displacement("Perlin", 512)
        curl = mean_displacement("Curl", 512)
        self.assertAlmostEqual(curl / perlin, 1.0, delta=0.25)

    def test_curl_is_resolution_independent(self):
        self.assertAlmostEqual(mean_displacement("Curl", 1024) / mean_displacement("Curl", 512), 1.0, delta=0.1)

    def test_curl_distorts_terrain(self):
        n = 256
        y, x = np.mgrid[0:n, 0:n].astype(np.float32)
        hm = (np.sin(x / 8.0) * np.sin(y / 8.0) * 20.0).astype(np.float32)
        out = np.asarray(to_cpu(DistortByNoiseFilter("Curl", 30.0, 150.0, 3, 1).apply(hm.copy(), 1000.0)))
        self.assertGreater(float(np.abs(out - hm).mean()), 2.0)


if __name__ == "__main__":
    unittest.main()
