"""
Mud sections: stretches of a road that turn into a rutted mud wallow.

A mud section is part of the road it lies on, not a road of its own: `Road.mud` holds inclusive
(first, last) sample ranges into the road's points, like `Road.bridges`. The road keeps its profile,
surface decal and AI line through the section; the section adds

- ruts carved into the surface (`mud_delta`, applied by `carve_roads`): two wheel ruts that wander in
  depth along the road, deep holes (up to twice the rut depth) where a rut's noise peaks (left and right independently, so the
  vehicle is thrown from axle to axle), a sag across the whole width and berms of pushed-out mud at the
  edges. It fades in and out over `RAMP` metres at each end, so the trail runs into it.
- the mud terrain material (BeamNG's `MUD` ground model: wheels sink ~0.15 m and lose grip), painted
  over the surface and shoulder (`mud_paint`).
- export decals (`beamng.decal_roads`): a mud surface, rut furrows on it and muddy water in the holes,
  plus scattered mud puddles along the rest of the road (`mud_puddles`).

Sections are planned per road (`plan_mud`) after the profiles: `Mud %` of the road's length, in
sections of about `Mud Length`, preferring the dips and flatter stretches where water collects, away
from bridges and road ends (junctions).
"""
import numpy as np

from src.core.roads import road_params, world_to_pixel

RAMP = 8.0              # m over which a section fades in/out at each end
END_CLEARANCE = 15.0    # m: no mud this close to either end of a road (junctions, destinations)
BRIDGE_CLEARANCE = 10.0  # m from a bridge span
SECTION_GAP = 25.0      # m of plain trail at least between two sections
TRACK = 1.7             # m: wheel track of a typical 4x4 (ruts at +-TRACK/2)
HOLE_WAVELENGTH = 7.0   # m: length scale of the rut depth variation (holes)


def _arclength(points):
    pts = np.asarray(points, dtype=np.float64)
    return np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(pts, axis=0), axis=1))])


def _hash01(k, seed, salt):
    """Deterministic pseudo-random values in [0, 1) for integer lattice points `k`."""
    k = np.asarray(k, dtype=np.int64)
    x = (k * 374761393 + (int(seed) & 0x7FFFFFFF) * 668265263 + int(salt) * 2246822519) & 0xFFFFFFFF
    x = ((x ^ (x >> 13)) * 1274126177) & 0xFFFFFFFF
    x = x ^ (x >> 16)
    return (x & 0xFFFFFF).astype(np.float64) / float(0x1000000)


def _noise1d(s, seed, salt, wavelength):
    """Smooth 1D value noise in [0, 1] along arc length `s` (two octaves)."""
    s = np.asarray(s, dtype=np.float64)
    out = np.zeros_like(s)
    total = 0.0
    for octave, amp in ((1.0, 0.7), (2.3, 0.3)):
        x = s / (wavelength / octave)
        k = np.floor(x).astype(np.int64)
        f = x - k
        f = f * f * (3.0 - 2.0 * f)
        a = _hash01(k, seed, salt * 7 + int(octave * 10))
        b = _hash01(k + 1, seed, salt * 7 + int(octave * 10))
        out += amp * (a * (1.0 - f) + b * f)
        total += amp
    return out / total


def rut_noise(seed, s):
    """(left, right, centre) depth factors in [0, 1] along arc length `s` of a road with mud seed."""
    # Value noise clusters around 0.5; stretch it so deep holes and firm humps both occur
    c = lambda v: np.clip((v - 0.5) * 2.0 + 0.5, 0.0, 1.0)  # noqa: E731
    return (c(_noise1d(s, seed, 1, HOLE_WAVELENGTH)), c(_noise1d(s, seed, 2, HOLE_WAVELENGTH)),
            c(_noise1d(s, seed, 3, 2.0 * HOLE_WAVELENGTH)))


def _smoothstep(x):
    x = np.clip(x, 0.0, 1.0)
    return x * x * (3.0 - 2.0 * x)


def mud_envelope(road):
    """Per centreline sample 0..1: how far into a mud section (1 inside, ramps at its ends), or None."""
    spans = getattr(road, "mud", None) or []
    if not spans or len(road.points) < 2:
        return None
    s = _arclength(road.points)
    env = np.zeros(len(s))
    for a, b in spans:
        sa, sb = s[a], s[b]
        ramp = min(RAMP, 0.3 * (sb - sa))
        e = _smoothstep((s - sa) / max(ramp, 1e-6)) * _smoothstep((sb - s) / max(ramp, 1e-6))
        e[(s < sa) | (s > sb)] = 0.0
        env = np.maximum(env, e)
    return env


def plan_mud(network, classes, seed=0):
    """
    Choose the mud sections of every road (sets `road.mud` and `road.mud_seed`). Deterministic for a
    seed and road order. Roads whose class has no `mud_share` get none.
    """
    for i, road in enumerate(network.roads):
        road.mud = []
        road.mud_seed = (int(seed) * 92821 + i * 7919 + 17) % (2 ** 31)
        p = classes.get(road.cls)
        if p is None or getattr(p, "mud_share", 0.0) <= 0 or road.heights is None or len(road.points) < 4:
            continue
        p = road_params(road, classes)
        s = _arclength(road.points)
        length = float(s[-1])
        mean_len = max(float(p.mud_length), 2.0 * RAMP + 2.0)
        if length < 2.0 * END_CLEARANCE + 0.6 * mean_len:
            continue
        z = np.asarray(road.heights, dtype=np.float64)
        grade = np.abs(np.diff(z) / np.maximum(np.diff(s), 1e-6))
        grade = np.concatenate([grade[:1], 0.5 * (grade[1:] + grade[:-1]), grade[-1:]])
        # Wet spots: dips of the profile (below the mean over +-30 m) and flat-ish ground
        ds = max(length / max(len(s) - 1, 1), 0.5)
        win = max(int(round(60.0 / ds)), 3)
        from scipy import ndimage
        local = ndimage.uniform_filter1d(z, win, mode="nearest")
        dip = np.clip((local - z) / 1.5, 0.0, 1.0)
        flat = np.clip(1.0 - grade / 0.30, 0.05, 1.0)
        score = flat * (0.25 + dip)
        ok = (s > END_CLEARANCE) & (s < length - END_CLEARANCE)
        for a, b in getattr(road, "bridges", None) or []:
            ok &= (s < s[a] - BRIDGE_CLEARANCE) | (s > s[b] + BRIDGE_CLEARANCE)
        score = score * ok
        if score.sum() <= 0:
            continue
        rng = np.random.RandomState(road.mud_seed)
        target = float(p.mud_share) * length
        if target < 0.6 * mean_len:
            # Short roads: a section with a probability that keeps the expected share
            if rng.uniform() > target / (0.6 * mean_len):
                continue
            target = 0.6 * mean_len
        taken = []        # (s0, s1)
        total = 0.0
        w = score ** 2
        for j in rng.choice(len(s), size=min(40, int((w > 0).sum())), replace=False, p=w / w.sum()):
            if total >= target * 0.9:
                break
            half = 0.5 * mean_len * rng.uniform(0.6, 1.4)
            s0, s1 = s[j] - half, s[j] + half
            # keep the whole section on allowed ground
            idx = np.flatnonzero((s >= s0) & (s <= s1))
            if len(idx) < 3 or not ok[idx].all():
                continue
            if any(s0 < t1 + SECTION_GAP and s1 > t0 - SECTION_GAP for t0, t1 in taken):
                continue
            taken.append((s0, s1))
            total += s1 - s0
        road.mud = sorted((int(np.searchsorted(s, s0)), int(np.searchsorted(s, s1, side="right") - 1))
                          for s0, s1 in taken)
    return network


def mud_delta(d, side, s, env, hw, edge, rut_depth, px, seed):
    """
    Height change (m, negative = down) of carved road pixels in a mud section.
    d: distance from the centreline (m); side: +1 left / -1 right of travel; s: arc length at the
    projection; env: section envelope 0..1; hw: half width; edge: half width of the flat strip;
    px: terrain cell (m). On a coarse grid the ruts widen into a trough with holes.
    """
    a = float(rut_depth)
    if a <= 0:
        return np.zeros_like(d)
    nl, nr, nc = rut_noise(seed, s)
    left = _smoothstep((side * d + 0.5) / 1.0)          # 1 on the left, 0 on the right, blended at the centre
    n = nl * left + nr * (1.0 - left)
    depth = a * (0.25 + 1.75 * n * n)                   # mean ~0.8 a, deep holes up to 2 a
    t = np.minimum(TRACK / 2.0, 0.6 * hw)              # hw / edge may be per pixel (tapered roads)
    rw = max(0.4, 0.5 * px)
    rut = np.exp(-((d - t) / rw) ** 2) * np.clip((hw + rw - d) / rw, 0.0, 1.0)
    sag = 0.4 * a * (0.5 + nc) * np.clip(1.0 - (d / np.maximum(hw, 1e-6)) ** 2, 0.0, 1.0)
    berm = 0.15 * a * np.sin(np.pi * np.clip((d - hw) / np.maximum(edge - hw, 1e-6), 0.0, 1.0))
    return env * (berm - sag - depth * rut)


def mud_paint(network, classes, size, n, threshold=0.35):
    """Bool (n, n): pixels that take the mud terrain material (surface, shoulder and one cell)."""
    from src.core.road_carving import project_pixels
    out = np.zeros((n, n), dtype=bool)
    if network is None:
        return out
    px = float(size) / max(n - 1, 1)
    for road in network.roads:
        env = mud_envelope(road)
        if env is None or road.cls not in classes:
            continue
        p = road_params(road, classes)
        reach = p.width / 2.0 + p.shoulder + px
        sel = env > 0
        # only the samples around the sections (and their neighbours, so projections stay exact)
        sel = np.convolve(sel.astype(float), np.ones(3), mode="same") > 0
        idx = np.flatnonzero(sel)
        pts = world_to_pixel(road.points[idx], size, n)
        proj = project_pixels(pts, [env[idx]], reach / px + 1.0, n)
        if proj is None:
            continue
        rows, cols, d_px, _j, (e,) = proj
        hit = (d_px * px <= reach) & (e >= threshold)
        out[rows[hit], cols[hit]] = True
    return out


def mud_field(network, classes, size, n, fade=5.0):
    """
    Float32 (n, n) 0..1: the section envelope over the surface and shoulder, fading to 0 over `fade`
    metres beyond them. A soft mask (the Mud Sections mask feature): nodes scoped out of it, such as
    rock noise, blend into the mud over the section's ramps and edges instead of stopping at a step.
    """
    from src.core.road_carving import project_pixels
    out = np.zeros((n, n), dtype=np.float32)
    if network is None:
        return out
    px = float(size) / max(n - 1, 1)
    for road in network.roads:
        env = mud_envelope(road)
        if env is None or road.cls not in classes:
            continue
        p = road_params(road, classes)
        inner = p.width / 2.0 + p.shoulder + 0.5 * px
        idx = np.flatnonzero(np.convolve((env > 0).astype(float), np.ones(3), mode="same") > 0)
        pts = world_to_pixel(road.points[idx], size, n)
        proj = project_pixels(pts, [env[idx]], (inner + fade) / px + 1.0, n)
        if proj is None:
            continue
        rows, cols, d_px, _j, (e,) = proj
        v = e * (1.0 - _smoothstep((d_px * px - inner) / max(fade, 1e-6)))
        out[rows, cols] = np.maximum(out[rows, cols], v.astype(np.float32))
    return out


def mud_flags(road, threshold=0.5):
    """Bool per sample: inside the body of a mud section (None without mud)."""
    env = mud_envelope(road)
    return None if env is None else env >= threshold


def mud_puddles(road, p, seed, per_km=0.0):
    """
    Muddy water decals of one road: [(s0, s1, offset, width, kind)] from arc length `s0` to `s1` at a
    lateral `offset` (+ left). kind "rut": water lying along a deep stretch of a rut inside a mud
    section (where the rut's depth noise is high); kind "patch": a small mud patch with water in it,
    `per_km` of them scattered along the rest of the road at the dips of the profile.
    """
    from scipy import ndimage
    out = []
    if road.heights is None or len(road.points) < 4:
        return out
    s = _arclength(road.points)
    length = float(s[-1])
    rng = np.random.RandomState((int(getattr(road, "mud_seed", seed)) + 4243) % (2 ** 31))
    env = mud_envelope(road)
    t = min(TRACK / 2.0, 0.6 * p.width / 2.0)
    if env is not None and float(getattr(p, "rut_depth", 0.0)) > 0:
        grid = np.arange(0.0, length, 0.5)
        e = np.interp(grid, s, env)
        nl, nr, _nc = rut_noise(road.mud_seed, grid)
        for side, nn in ((1.0, nl), (-1.0, nr)):
            wet = (nn > 0.5) & (e > 0.6)
            f = np.concatenate([[False], wet, [False]]).astype(np.int8)
            for a, b in zip(np.flatnonzero(np.diff(f) == 1), np.flatnonzero(np.diff(f) == -1) - 1):
                if grid[b] - grid[a] < 2.0:
                    continue
                wd = float(np.clip(0.8 + 0.8 * float(nn[a:b + 1].max() - 0.5), 0.8, 1.3))
                out.append((float(grid[a]), float(grid[b]), side * t + float(rng.normal(0.0, 0.06)), wd, "rut"))
    if per_km > 0 and length > 30.0:
        z = np.asarray(road.heights, dtype=np.float64)
        g = np.abs(np.diff(z) / np.maximum(np.diff(s), 1e-6))
        grade = np.concatenate([g[:1], 0.5 * (g[1:] + g[:-1]), g[-1:]])
        dip = (z <= ndimage.minimum_filter1d(z, 25, mode="nearest") + 1e-3) & (grade < 0.08)
        ok = (s > 8.0) & (s < length - 8.0)
        if env is not None:
            ok &= np.convolve(env > 0, np.ones(9), mode="same") == 0
        for a, b in getattr(road, "bridges", None) or []:
            ok &= (s < s[a] - 6.0) | (s > s[b] + 6.0)
        weight = np.where(dip, 1.0, 0.1) * ok
        sites = int(rng.poisson(per_km * length / 1000.0))
        if sites > 0 and weight.sum() > 0:
            chosen = []
            for j in rng.choice(len(s), size=min(sites * 4, int((weight > 0).sum())), replace=False,
                                p=weight / weight.sum()):
                if all(abs(s[j] - s[c]) > 12.0 for c in chosen):
                    chosen.append(j)
                if len(chosen) >= sites:
                    break
            for j in chosen:
                ln = float(rng.uniform(4.0, 8.0))
                wd = float(min(rng.uniform(2.2, 3.4), p.width + 0.6))
                out.append((float(s[j]) - ln / 2.0, float(s[j]) + ln / 2.0, float(rng.normal(0.0, 0.2)), wd,
                            "patch"))
    return out
