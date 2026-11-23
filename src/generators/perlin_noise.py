import numpy as np
from src.core.backend import xp, ndimage, to_device


def generate_perlin_noise_2d_fast(shape, scale=100.0, octaves=6, persistence=0.5, lacunarity=2.0, seed=0, terrain_size=1000.0, style="Standard"):
    """
    Fast Perlin-like noise: random lattices upsampled with cubic spline interpolation.
    Styles: Standard, Billowy, Ridged, Plateau

    Lattices are drawn on the CPU (small, and keeps results identical across backends);
    the expensive full-resolution upsampling runs on the active backend (GPU when available).
    Returns an `xp` float32 array.
    """
    # Local RNG: same sequence as np.random.seed(seed) without touching global state
    # (generation runs on a worker thread).
    rng = np.random.RandomState(seed)

    height, width = shape
    noise = xp.zeros(shape, dtype=xp.float32)
    max_amp = 0.0

    for octave in range(octaves):
        freq = lacunarity ** octave
        amp = persistence ** octave
        max_amp += amp

        # Calculate grid density based on physical unit scaling
        wavelength = scale / freq if freq > 0 else scale
        if wavelength < 0.001: wavelength = 0.001

        # Cap at the output resolution: denser lattices can't be represented (they only
        # alias) and grow exponentially with octave count (20480^2 at 12 octaves).
        density = min(max(4, int(terrain_size / wavelength)), max(height, width))
        grid = to_device(rng.randn(density, density).astype(np.float32))

        # Upsample to full resolution using smooth interpolation
        zoom_factor = (height / density, width / density)
        octave_noise = ndimage.zoom(grid, zoom_factor, order=3)  # Cubic interpolation

        # Ensure exact size
        octave_noise = octave_noise[:height, :width]

        # Apply Style
        if style == "Billowy":
            octave_noise = xp.abs(octave_noise) * 2.0 - 1.0
        elif style == "Ridged":
            octave_noise = 1.0 - xp.abs(octave_noise)
            octave_noise = octave_noise * 2.0 - 1.0
        elif style == "Plateau":
             octave_noise = xp.clip(octave_noise * 2.0, -1.0, 1.0)

        noise += octave_noise * amp

    # Normalize result roughly to -1..1
    if max_amp > 0:
        noise /= max_amp

    return noise


class PerlinNoiseGenerator:
    """Fast Perlin noise generator using spline zoom interpolation"""

    def __init__(self, scale=100.0, octaves=6, persistence=0.5, lacunarity=2.0, seed=0, amplitude=50.0, style="Standard"):
        self.scale = scale
        self.octaves = octaves
        self.persistence = persistence
        self.lacunarity = lacunarity
        self.seed = seed
        self.amplitude = amplitude
        self.style = style

    def generate(self, size, terrain_size=1000.0):
        """Generate Perlin noise heightmap (`xp` array)"""
        noise = generate_perlin_noise_2d_fast(
            (size, size),
            scale=self.scale,
            octaves=self.octaves,
            persistence=self.persistence,
            lacunarity=self.lacunarity,
            seed=self.seed,
            terrain_size=terrain_size,
            style=self.style
        )

        # Scale to desired amplitude
        return noise * self.amplitude
