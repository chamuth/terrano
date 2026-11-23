"""
Still images of a level through the Real preview renderer (BeamNG level previews), offscreen.

`render_shots` builds its own standalone GL context, so it can run on a worker thread next to the
editor's Real view. Images are rendered at SUPERSAMPLE x the output size and downsampled.
"""
import math
import time

import numpy as np

from src.preview import camera as cam_mod

PREVIEW_SIZE = (800, 600)        # what stock levels ship (info.json previews and spawn previews)
SUPERSAMPLE = 2
SETTLE_FRAMES = 40               # TAA history and auto exposure after the view is ready
FRAME_DT = 0.1                   # simulated seconds per settle frame (exposure adapts over ~1.5 s)
STABLE_FRAMES = 3                # frames in a row without pending loads before settling
LOAD_POLL = 0.05                 # s between frames while assets load


def _heading(dx, dy):
    """Camera yaw (degrees from north, clockwise) looking along BeamNG (dx, dy)."""
    return math.degrees(math.atan2(dx, dy)) % 360.0


def _bend(roads, away_from, min_dist, size, margin):
    """(x, y) of the tightest bend on `roads` (BeamNG (n, 2) polylines) at least `min_dist` from
    `away_from` and `margin` inside the map (the farthest such point when none is that far); None
    without roads."""
    best, best_k, far, far_d = None, -1.0, None, -1.0
    for pts in roads:
        p = np.asarray(pts, np.float64)
        if len(p) < 5:
            continue
        a, b, c = p[:-4], p[2:-2], p[4:]
        u, v = b - a, c - b
        nu, nv = np.linalg.norm(u, axis=1), np.linalg.norm(v, axis=1)
        turn = np.arccos(np.clip(np.einsum("ij,ij->i", u, v) / np.maximum(nu * nv, 1e-9), -1.0, 1.0))
        k = turn / np.maximum(nu + nv, 1e-6)                    # curvature, 1/m
        inside = np.all((b >= margin) & (b <= size - margin), axis=1)
        if not inside.any():
            continue
        dist = np.linalg.norm(b - np.asarray(away_from, np.float64), axis=1)
        i = int(np.argmax(np.where(inside, dist, -1.0)))
        if dist[i] > far_d:
            far, far_d = b[i], dist[i]
        ok = inside & (dist >= min_dist)
        if ok.any():
            j = int(np.argmax(np.where(ok, k, -1.0)))
            if k[j] > best_k:
                best, best_k = b[j], k[j]
    return best if best is not None else far


def level_shots(scene, spawn_xyz=None, spawn_dir=None, roads=()):
    """
    {name: Camera} for a level's previews, in BeamNG coordinates:
    "spawn_aerial" (the road around the spawn from ~200 m), "bend_aerial" (the tightest bend on the
    roads at least 400 m from it and 250 m inside the map) and "spawn" (eye height at the spawn,
    looking along the road). Without a spawn the map centre stands in for it. Aerial cameras look
    within 60 deg of away from the sun (lit, not backlit), turned as far towards the map centre as
    that allows, so the map's edge stays out of view. (Whole-map views were tried: at that scale
    the forest is dark impostors under haze, which makes poor previews.)
    """
    size = float(scene.size)
    sun = np.asarray(scene.sky.sun_dir, np.float64)
    away = _heading(-sun[0], -sun[1]) if np.hypot(sun[0], sun[1]) > 1e-3 else 45.0

    def aerial(x, y):
        to_centre = np.array([size / 2 - x, size / 2 - y])
        if np.linalg.norm(to_centre) < 1.0:
            yaw = away + 40.0
        else:
            yaws = away + np.arange(-60.0, 61.0, 10.0)
            r = np.radians(yaws)
            yaw = float(yaws[np.argmax(np.sin(r) * to_centre[0] + np.cos(r) * to_centre[1])])
        return cam_mod.Camera(center=(x, y, float(scene.drive_height(x, y))), distance=min(200.0, size * 0.3),
                              yaw=yaw % 360.0, pitch=-28.0, fov=55.0)

    sx, sy = (float(spawn_xyz[0]), float(spawn_xyz[1])) if spawn_xyz is not None else (size / 2, size / 2)
    shots = {"spawn_aerial": aerial(sx, sy)}
    bend = _bend(roads, (sx, sy), min(400.0, size * 0.25), size, min(250.0, size * 0.2))
    if bend is not None:
        shots["bend_aerial"] = aerial(float(bend[0]), float(bend[1]))
    if spawn_xyz is None:
        return shots
    shots["spawn"] = spawn_eye(scene, spawn_xyz, spawn_dir)
    return shots


def spawn_eye(scene, spawn_xyz, spawn_dir=None):
    """Eye-height camera a few metres behind a spawn (BeamNG x, y), looking along `spawn_dir`
    (BeamNG (dx, dy)), so the road ahead fills the lower half."""
    sx, sy = float(spawn_xyz[0]), float(spawn_xyz[1])
    d = np.asarray(spawn_dir if spawn_dir is not None else (0.0, 1.0), np.float64)
    d = d / max(np.linalg.norm(d), 1e-9)
    eye = cam_mod.Camera(mode="fly", position=(sx - d[0] * 6.0, sy - d[1] * 6.0, 0.0), yaw=_heading(d[0], d[1]),
                         pitch=-3.0, eye_height=True, fov=60.0)
    eye.position = tuple(eye.clamp(eye.position, lambda x, y: scene.drive_height(x, y)))
    return eye


def render_still(renderer, ctx, cam, W, H, fbo, now=0.0, deadline=None):
    """
    Render `cam` into `fbo` (W x H) until the renderer has nothing left to load (or `deadline`,
    a time.time() value, passes), then settle TAA and exposure. Returns (PIL RGB image (W x H),
    the simulated time after the last frame, complete).
    """
    from PIL import Image
    complete = True
    stable = 0
    while stable < STABLE_FRAMES:
        now += FRAME_DT
        renderer.render(cam, W, H, fbo, now=now)
        stable = 0 if renderer.busy else stable + 1
        if renderer.busy:          # leave the loader threads the GIL (a tight loop starved them ~4x)
            time.sleep(LOAD_POLL)
        if deadline is not None and time.time() > deadline:
            complete = False
            break
    for _ in range(SETTLE_FRAMES):
        now += FRAME_DT
        renderer.render(cam, W, H, fbo, now=now)
    ctx.finish()
    img = Image.frombytes("RGB", (W, H), fbo.read(components=3)).transpose(Image.Transpose.FLIP_TOP_BOTTOM)
    return img, now, complete


def render_shots(scene, cameras, catalog=None, size=PREVIEW_SIZE, supersample=SUPERSAMPLE, timeout=150.0,
                 settings=None, progress=None, shape_sources=None):
    """
    {name: PIL RGB image} of `scene` from each camera (Renderer defaults: GT7, auto exposure, AO,
    TAA; `shape_sources` = Renderer.shape_sources, shapes made in memory). Waits for models, textures and
    grass to stream in (at most `timeout` s in all; after that
    the shots are taken as they are and `complete` is False). Returns (images, complete).
    """
    import moderngl
    from PIL import Image
    from src.preview.render import Renderer

    W, H = int(size[0] * supersample), int(size[1] * supersample)
    ctx = moderngl.create_standalone_context(require=330)
    fbo = ctx.framebuffer(ctx.renderbuffer((W, H), 4), ctx.depth_renderbuffer((W, H)))
    r = Renderer(ctx, catalog)
    r.shape_sources.update(shape_sources or {})
    images, complete = {}, True
    try:
        if settings:
            r.settings.update(settings)
        r.set_scene(scene)
        deadline = time.time() + timeout
        now = 0.0
        for k, (name, cam) in enumerate(cameras.items()):
            if progress is not None:
                progress(k / len(cameras), name)
            img, now, ok = render_still(r, ctx, cam, W, H, fbo, now, deadline)
            complete = complete and ok
            if supersample != 1:
                img = img.resize((int(size[0]), int(size[1])), Image.Resampling.LANCZOS)
            images[name] = img
    finally:
        r.release()
        fbo.release()
        ctx.release()
    return images, complete
