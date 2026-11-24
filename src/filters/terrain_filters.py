"""
Terrain filters for heightfield operations.
Implements Distort by Noise, Terrace, and Clip filters.
"""
import numpy as np
from src.core.backend import xp, ndimage, to_device

class DistortByNoiseFilter:
    """
    Distort by Noise - Advects terrain through a noise field
    
    Rearranges existing height values by displacing them through
    a noise field, creating natural variation and breaking up patterns.
    """
    
    def __init__(self, noise_type="Perlin", amplitude=10.0, element_size=50.0, 
                 substeps=1, seed=42):
        self.noise_type = noise_type
        self.amplitude = amplitude
        self.element_size = element_size
        self.substeps = max(1, substeps)
        self.seed = seed
    
    def _generate_displacement_field(self, size, terrain_size):
        """Generate 2D displacement vectors using noise."""
        noise_x = None
        noise_y = None

        if self.noise_type == "Perlin":
            from src.generators.perlin_noise import PerlinNoiseGenerator
            gen = PerlinNoiseGenerator(self.element_size, 4, 0.5, 2.0, self.seed, 1.0)
            noise_x = gen.generate(size, terrain_size)
            gen_y = PerlinNoiseGenerator(self.element_size, 4, 0.5, 2.0, self.seed + 1, 1.0)
            noise_y = gen_y.generate(size, terrain_size)
            
        elif self.noise_type == "Simplex":
            from src.generators.noise_library import SimplexNoiseGenerator
            gen = SimplexNoiseGenerator(self.element_size, 4, 0.5, 2.0, self.seed, 1.0)
            noise_x = gen.generate(size, terrain_size)
            gen_y = SimplexNoiseGenerator(self.element_size, 4, 0.5, 2.0, self.seed + 1, 1.0)
            noise_y = gen_y.generate(size, terrain_size)
            
        elif self.noise_type == "Curl":
            # Curl noise (perpendicular gradients)
            from src.generators.perlin_noise import PerlinNoiseGenerator
            # Persistence 0.25: each octave's gradient is then half the previous one, as in the
            # Perlin field (at 0.5 every octave's gradient would be equally strong, which is choppy)
            gen = PerlinNoiseGenerator(self.element_size, 4, 0.25, 2.0, self.seed, 1.0)
            potential = gen.generate(size, terrain_size)
            
            # Compute gradients (on the backend the generator produced)
            # Gradient returns list [gy, gx] for 2D
            grads = xp.gradient(potential)
            # Per-pixel gradients of a unit noise are ~1 / (feature size in pixels): scale them back
            # (0.46 x feature size gives the same mean displacement as the Perlin field), so Distort
            # Amplitude moves terrain as far as with Perlin / Simplex at any resolution
            element_px = max(self.element_size * size / terrain_size, 1.0)
            gy, gx = grads[0] * (0.46 * element_px), grads[1] * (0.46 * element_px)

            # Curl: rotate 90 degrees
            noise_x = -gy
            noise_y = gx
        else:
            noise_x = np.zeros((size, size))
            noise_y = np.zeros((size, size))
        
        # Move to device
        return to_device(noise_x), to_device(noise_y)
    
    def apply(self, heightmap, terrain_size=1000.0):
        """Apply distortion filter to heightmap."""
        size = heightmap.shape[0]
        
        # Generate displacement field
        disp_x, disp_y = self._generate_displacement_field(size, terrain_size)
        
        # Scale displacement by amplitude
        pixels_per_unit = size / terrain_size
        disp_x = disp_x * self.amplitude * pixels_per_unit
        disp_y = disp_y * self.amplitude * pixels_per_unit
        
        # Apply displacement in substeps
        result = heightmap.copy()
        step_size = 1.0 / self.substeps
        
        # Pixel coordinates as broadcastable row/column vectors (built once, not per substep)
        x_coords = xp.arange(size, dtype=xp.float32)[None, :]
        y_coords = xp.arange(size, dtype=xp.float32)[:, None]
        disp_x = (disp_x * step_size).astype(xp.float32)
        disp_y = (disp_y * step_size).astype(xp.float32)

        for step in range(self.substeps):
            # Apply displacement, clamped to valid range
            x_new = xp.clip(x_coords + disp_x, 0, size - 1)
            y_new = xp.clip(y_coords + disp_y, 0, size - 1)

            # Bilinear interpolation
            x0f = xp.floor(x_new)
            x0 = x0f.astype(xp.int32)
            x1 = xp.minimum(x0 + 1, size - 1)
            y0f = xp.floor(y_new)
            y0 = y0f.astype(xp.int32)
            y1 = xp.minimum(y0 + 1, size - 1)
            
            wx = x_new - x0f  # float32 (float - int32 would promote to float64)
            wy = y_new - y0f
            
            # Sample and interpolate
            # Note: indexing with arrays works in CuPy
            val_00 = result[y0, x0]
            val_01 = result[y0, x1]
            val_10 = result[y1, x0]
            val_11 = result[y1, x1]
            
            result = (1 - wy) * ((1 - wx) * val_00 + wx * val_01) + \
                     wy * ((1 - wx) * val_10 + wx * val_11)
        
        return result


class TerraceFilter:
    """
    Terrace Filter - Creates stepped geological layers
    
    Quantizes height values to create plateau-like formations.
    """
    
    def __init__(self, step_count=10, step_height=None, smoothness=0.1):
        self.step_count = step_count
        self.step_height = step_height  # If None, auto-calculate from range
        self.smoothness = smoothness  # 0-1, blend factor
    
    def apply(self, heightmap, terrain_size=1000.0):
        """Apply terrace filter to heightmap."""
        h_min = heightmap.min()
        h_max = heightmap.max()
        h_range = h_max - h_min
        
        if h_range < 1e-8:
            return heightmap.copy()
        
        # Determine step height
        if self.step_height is not None:
            step_h = self.step_height
        else:
            step_h = h_range / self.step_count
        
        # Normalize to 0-1
        normalized = (heightmap - h_min) / h_range
        
        # Quantize to steps
        step_index = normalized * self.step_count
        terraced = xp.floor(step_index) / self.step_count
        
        # Blend with original for smoothness
        if self.smoothness > 0:
            blend_factor = 1.0 - self.smoothness
            terraced = blend_factor * terraced + self.smoothness * normalized
        
        # Scale back to original range
        result = terraced * h_range + h_min
        
        return result


def contour_terraces(heightmap, terrain_size, step_height, riser_width=1.0, bund_height=0.0,
                     smoothing=10.0, bund_width=0.8):
    """
    Terraces of a fixed height that follow the contours, like rice paddies or tea benches cut into a
    hillside: flat beds of `step_height` (m) rise, and each bed climbs to the next over a riser
    `riser_width` metres wide in plan (0 = a vertical step), measured against the local slope so
    risers stay narrow on gentle and steep ground alike. `bund_height` raises a low earth wall
    (`bund_width` m) along each bed's outer (downhill) edge, as paddies have. The contours are taken
    from the terrain smoothed over `smoothing` metres, so the beds run in smooth curves, and the beds
    are flat (the detail of the input is dropped).
    """
    hm = xp.asarray(heightmap, dtype=xp.float32)
    n = hm.shape[0]
    cell = float(terrain_size) / max(n - 1, 1)
    step = max(float(step_height), 1e-3)
    sigma = float(smoothing) / cell
    hs = ndimage.gaussian_filter(hm, sigma) if sigma > 0.3 else hm
    gz, gx = xp.gradient(hs, cell)
    g = xp.maximum(xp.sqrt(gx * gx + gz * gz), xp.float32(1e-3))
    lo = xp.floor(hs / step) * step
    frac = hs - lo                                   # height above this bed's level
    out = lo
    if riser_width > 0:
        dist_up = (step - frac) / g                  # plan distance (m) to the next contour above
        t = xp.clip(1.0 - dist_up / float(riser_width), 0.0, 1.0)
        out = out + step * (t * t * (3.0 - 2.0 * t))
    if bund_height > 0 and bund_width > 0:
        dist_down = frac / g                         # plan distance (m) from the bed's outer edge
        u = xp.clip(dist_down / float(bund_width), 0.0, 1.0)
        out = out + float(bund_height) * xp.sin(u * xp.float32(np.pi))
    return out.astype(xp.float32)


class ClipFilter:
    """
    Clip Filter - Limits height to min/max values
    
    Clamps terrain elevation with optional soft falloff.
    """
    
    def __init__(self, min_height=None, max_height=None, soft_clip_strength=0.0):
        self.min_height = min_height
        self.max_height = max_height
        self.soft_clip_strength = soft_clip_strength  # 0-1, softness
    
    def _soft_clip(self, values, threshold, is_min=True):
        """Apply soft clipping with smooth transition."""
        if self.soft_clip_strength <= 0:
            if is_min:
                return xp.maximum(values, threshold)
            else:
                return xp.minimum(values, threshold)
        
        # Soft clip range
        soft_range = self.soft_clip_strength * 50.0  # Arbitrary scaling
        
        if is_min:
            # Smooth transition below threshold
            diff = threshold - values
            blend = xp.clip(diff / soft_range, 0, 1)
            return values * (1 - blend) + threshold * blend
        else:
            # Smooth transition above threshold
            diff = values - threshold
            blend = xp.clip(diff / soft_range, 0, 1)
            return values * (1 - blend) + threshold * blend
    
    def apply(self, heightmap, terrain_size=1000.0):
        """Apply clip filter to heightmap."""
        result = heightmap.copy()
        
        if self.min_height is not None:
            result = self._soft_clip(result, self.min_height, is_min=True)
        
        if self.max_height is not None:
            result = self._soft_clip(result, self.max_height, is_min=False)
        
        return result
