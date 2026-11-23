
import numpy as np
from functools import lru_cache


@lru_cache(maxsize=2)
def _grid_faces(rows, cols):
    """Triangle indices for a rows x cols vertex grid (depends only on shape, so cached).

    Per quad: TL, BL, BR and TL, BR, TR. Treat the returned array as read-only.
    """
    idx = np.arange(rows * cols, dtype=np.uint32).reshape(rows, cols)
    tl = idx[:-1, :-1].ravel()
    tr = idx[:-1, 1:].ravel()
    bl = idx[1:, :-1].ravel()
    br = idx[1:, 1:].ravel()
    faces = np.column_stack([tl, bl, br, tl, br, tr]).reshape(-1, 3)
    faces.flags.writeable = False
    return faces

class TerrainData:
    def __init__(self, size=512, scale=1000.0):
        """
        Args:
            size: Resolution of heightmap (1024x1024 grid)
            scale: Physical size in world units (1000 = 1km)
        """
        self.size = size
        self.scale = scale
        self.heightmap = np.zeros((size, size), dtype=np.float32)
        
    @property
    def shape(self):
        return self.heightmap.shape
        
    def reset(self):
        self.heightmap.fill(0.0)

    def get_vertex_data(self, max_resolution=None):
        """
        Mesh data for the heightmap: (vertices, normals, faces), float32/float32/uint32.

        max_resolution: if set, the grid is resampled (nearest sample, edges kept) so
            neither side exceeds it. Used for the interactive preview, where a full
            4096^2 mesh (33M triangles) is far too heavy to rebuild on every change.
        """
        hm = self.heightmap
        rows, cols = hm.shape
        if max_resolution and max(rows, cols) > max_resolution:
            r_idx = np.linspace(0, rows - 1, min(rows, max_resolution)).round().astype(np.intp)
            c_idx = np.linspace(0, cols - 1, min(cols, max_resolution)).round().astype(np.intp)
            hm = hm[np.ix_(r_idx, c_idx)]
            rows, cols = hm.shape
        hm = hm.astype(np.float32, copy=False)

        # X/Z span -scale/2 .. scale/2; Y is height
        x = np.linspace(-self.scale / 2, self.scale / 2, cols, dtype=np.float32)
        z = np.linspace(-self.scale / 2, self.scale / 2, rows, dtype=np.float32)
        vertices = np.empty((rows, cols, 3), dtype=np.float32)
        vertices[..., 0] = x[None, :]
        vertices[..., 1] = hm
        vertices[..., 2] = z[:, None]

        # Normal of y = h(x, z) is (-dh/dx, 1, -dh/dz), normalised
        spacing = self.scale / (rows - 1)
        dz, dx = np.gradient(hm, spacing)
        normals = np.empty((rows, cols, 3), dtype=np.float32)
        normals[..., 0] = -dx
        normals[..., 1] = 1.0
        normals[..., 2] = -dz
        normals /= np.sqrt(np.einsum('...i,...i->...', normals, normals))[..., None]

        return vertices.reshape(-1, 3), normals.reshape(-1, 3), _grid_faces(rows, cols)
