
import numpy as np
import heapq
from src.core.backend import to_cpu, to_device, xp, ndimage

# D8 neighbour offsets, in the order used for tie-breaking (first strictly-lowest wins).
_D8 = [(-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1)]


def fill_sinks(dem, epsilon=1e-4):
    """
    Fills depressions using Priority-Flood+epsilon (Barnes et al., 2014).

    Every filled cell is raised to at least `epsilon` above the cell it drains into, so
    filled depressions and flats keep a strict downhill path to the edge. Without this,
    filled areas are perfectly flat and D8 flow (which needs a strictly lower neighbour)
    stops there, breaking rivers into fragments.

    The loop runs over plain Python lists, which is several times faster than indexing
    NumPy arrays element by element.

    Args:
        dem: Input Digital Elevation Model (NumPy or CuPy).
        epsilon: Minimum drop added along filled paths.

    Returns:
        Filled DEM (float64), on the same device as the input.
    """
    dem_cpu = to_cpu(dem).astype(np.float64)
    rows, cols = dem_cpu.shape
    z = dem_cpu.ravel().tolist()
    out = list(z)
    closed = bytearray(rows * cols)

    # 1. Seed the queue with all edge cells
    heap = []
    edge = set(range(cols)) | set(range((rows - 1) * cols, rows * cols))
    edge |= {r * cols for r in range(rows)} | {r * cols + cols - 1 for r in range(rows)}
    for i in edge:
        closed[i] = 1
        heap.append((z[i], i))
    heapq.heapify(heap)

    pop, push = heapq.heappop, heapq.heappush
    inner_offsets = tuple(dr * cols + dc for dr, dc in _D8)

    # 2. Flood inward from the lowest open cell
    while heap:
        e, i = pop(heap)
        r, c = divmod(i, cols)
        if 0 < r < rows - 1 and 0 < c < cols - 1:
            neighbours = [i + o for o in inner_offsets]
        else:
            neighbours = [(r + dr) * cols + (c + dc) for dr, dc in _D8
                          if 0 <= r + dr < rows and 0 <= c + dc < cols]
        floor = e + epsilon
        for j in neighbours:
            if not closed[j]:
                closed[j] = 1
                v = z[j]
                if v < floor:
                    v = floor
                out[j] = v
                push(heap, (v, j))

    filled = np.asarray(out, dtype=np.float64).reshape(rows, cols)
    if hasattr(dem, 'device'):
        return to_device(filled)
    return filled


def _d8_receivers(dem):
    """Flat index of each cell's steepest strictly-lower D8 neighbour, or -1 (vectorised)."""
    rows, cols = dem.shape
    padded = np.pad(dem, 1, constant_values=np.inf)
    best = dem.copy()
    receiver = np.full(dem.shape, -1, dtype=np.int64)
    r_idx = np.arange(rows)[:, None]
    c_idx = np.arange(cols)[None, :]
    for dr, dc in _D8:
        neighbour = padded[1 + dr:1 + dr + rows, 1 + dc:1 + dc + cols]
        lower = neighbour < best
        best = np.where(lower, neighbour, best)
        receiver = np.where(lower, (r_idx + dr) * cols + (c_idx + dc), receiver)
    return receiver.ravel()


def compute_flow_accumulation(dem):
    """
    Computes D8 Flow Accumulation.

    Instead of visiting cells one by one in elevation order (a Python loop over every
    pixel), flow is pushed downstream in waves: each wave moves the accumulation of all
    cells whose upstream donors are finished, using vectorised scatter-adds. The result is
    identical; the number of waves equals the longest flow path.

    Args:
        dem: Filled DEM.

    Returns:
        Accumulation array (number of upstream cells, including the cell itself), float32,
        on the same device as the input.
    """
    dem_cpu = to_cpu(dem)
    rows, cols = dem_cpu.shape
    n = rows * cols

    receiver = _d8_receivers(dem_cpu)
    acc = np.ones(n, dtype=np.float64)

    has_receiver = receiver >= 0
    pending_donors = np.bincount(receiver[has_receiver], minlength=n)
    frontier = np.flatnonzero(pending_donors == 0)

    while frontier.size:
        targets = receiver[frontier]
        flows = targets >= 0
        frontier, targets = frontier[flows], targets[flows]
        if not targets.size:
            break
        np.add.at(acc, targets, acc[frontier])
        np.subtract.at(pending_donors, targets, 1)
        targets = np.unique(targets)
        frontier = targets[pending_donors[targets] == 0]

    acc = acc.reshape(rows, cols).astype(np.float32)
    if hasattr(dem, 'device'):
        return to_device(acc)
    return acc


def carve_rivers(heightmap, accumulation, threshold=100.0, strength=1.0, width=1.0):
    """
    Carves rivers into heightmap based on accumulation.
    Depth grows with log(accumulation) above `threshold`; `width` blurs the carve map.
    """
    hm = xp.asarray(heightmap)
    acc = xp.asarray(accumulation)

    log_acc = xp.log1p(acc)
    log_threshold = float(np.log1p(threshold))

    intensity = xp.maximum(0.0, log_acc - log_threshold)
    carve_map = (intensity * strength).astype(xp.float32)

    if width > 0.1:
        carve_map = ndimage.gaussian_filter(carve_map, sigma=width)

    return hm - carve_map
