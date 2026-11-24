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


def _slope_plane(n=257, size=256.0, grade=0.25):
    c = np.linspace(-size / 2, size / 2, n)
    x, z = np.meshgrid(c, c)
    return (grade * z + 0.02 * x).astype(np.float32), size


class TestContourTerraces(unittest.TestCase):
    def test_flat_beds_of_the_step_height(self):
        from src.filters.terrain_filters import contour_terraces
        hm, size = _slope_plane()
        t = np.asarray(to_cpu(contour_terraces(hm, size, 1.5, riser_width=1.0, smoothing=0.0)))
        inner = (slice(20, -20), slice(20, -20))
        # ~14 deg slope, 1.5 m steps: 6 m beds and 1 m risers -> most of the ground lies on a bed level
        on_bed = np.isclose(t[inner] / 1.5, np.round(t[inner] / 1.5), atol=1e-3)
        self.assertGreater(on_bed.mean(), 0.75)
        self.assertLess(np.abs(t - hm)[inner].max(), 1.5 + 1e-3)

    def test_bunds_on_the_outer_edges(self):
        from src.filters.terrain_filters import contour_terraces
        hm, size = _slope_plane()
        plain = np.asarray(to_cpu(contour_terraces(hm, size, 1.5, riser_width=1.0, smoothing=0.0)))
        bund = np.asarray(to_cpu(contour_terraces(hm, size, 1.5, riser_width=1.0, bund_height=0.3,
                                                  smoothing=0.0, bund_width=2.0)))
        d = (bund - plain)[20:-20, 20:-20]
        self.assertAlmostEqual(float(d.max()), 0.3, delta=0.05)
        self.assertGreaterEqual(float(d.min()), -1e-4)
        self.assertLess((d > 0.01).mean(), 0.5)          # only a band along each edge

    def test_filter_entity_modes(self):
        from src.core.scene import FilterEntity
        from src.filters.terrain_filters import TerraceFilter
        hm, size = _slope_plane()
        f = FilterEntity("Filter")
        f.set_property("Type", "Terrace")
        self.assertFalse(f.properties["Terrace Step Height"].get("visible", True))
        out, _ = f.process(hm.copy(), terrain_size=size)
        ref = TerraceFilter(10, None, 0.1).apply(hm.copy(), size)        # Step Count mode is unchanged
        np.testing.assert_allclose(np.asarray(to_cpu(out)), np.asarray(to_cpu(ref)), atol=1e-4)
        f.set_property("Terrace Mode", "Contours")
        self.assertTrue(f.properties["Terrace Step Height"].get("visible", True))
        self.assertFalse(f.properties["Terrace Step Count"].get("visible", True))
        f.set_property("Terrace Smoothness", 0.0)
        f.set_property("Terrace Contour Smoothing", 0.0)
        out, _ = f.process(hm.copy(), terrain_size=size)
        beds = np.asarray(to_cpu(out))[40:-40, 40:-40]
        self.assertGreater(np.isclose(beds / 1.5, np.round(beds / 1.5), atol=1e-3).mean(), 0.6)
