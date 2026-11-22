"""Real preview lighting and post-processing: tone mappers, exposure, sky light, terrain AO, material
data maps, and the GL passes (shader tone mapping against numpy, AO, TAA, every setting)."""
import math
import os
import shutil
import tempfile
import unittest
from unittest import mock

import numpy as np

from src.preview import post
from src.preview.lighting import terrain_ao


def gl_context(test):
    try:
        import moderngl
        return moderngl.create_standalone_context(require=330)
    except Exception as e:
        test.skipTest(f"no OpenGL 3.3: {e}")


class TestToneMapping(unittest.TestCase):
    def test_curves(self):
        x = np.geomspace(1e-4, 1e4, 200)
        for mode in post.TONEMAPPERS:
            out = post.tonemap(np.column_stack([x, x, x]), mode)
            self.assertTrue(np.all(np.diff(out[:, 0]) >= -1e-9), f"{mode} monotonic")
            self.assertTrue(np.all((out >= 0) & (out <= 1)), mode)
            self.assertLess(out[0, 0], 0.02, f"{mode}: black stays black")
            self.assertGreater(out[-1, 0], 0.97, f"{mode}: highlights reach white")
            np.testing.assert_allclose(out[:, 0], out[:, 1], atol=2e-3, err_msg=f"{mode} keeps greys neutral")
        self.assertEqual(float(post.tonemap([[0.0, 0.0, 0.0]])[0, 0]), 0.0)

    def test_gt7(self):
        # The SDR mapping reaches 1.0 at paper white (250 nits = frame buffer 2.5) and stays there
        w = post.GT7_SDR_PAPER_WHITE / post.GT7_REFERENCE_LUMINANCE
        out = post.gt7_sdr([[w * 1.5] * 3, [w * 50] * 3, [0.5, 1.23, 0.75]])
        np.testing.assert_allclose(out[:2], 1.0, atol=1e-3)
        self.assertTrue(np.all(out[2] < 1.0) and out[2, 1] > out[2, 2] > out[2, 0], "keeps the hue order")
        # ICtCp round trip
        rgb = np.array([[0.2, 0.5, 0.9], [3.0, 1.0, 0.1]])
        np.testing.assert_allclose(post.ictcp_to_rgb2020(post.rgb2020_to_ictcp(rgb)), rgb, rtol=2e-3, atol=1e-5)
        # Curve: continuous at the start of the shoulder
        c = post.GT7Curve(w, *post.GT7_CURVE)
        x0 = c.linear * c.peak
        self.assertAlmostEqual(float(c(x0 - 1e-6)), float(c(x0 + 1e-6)), places=3)

    def test_exposure(self):
        # A metered scene's average lands at the same frame-buffer value at any brightness
        for lum in (5.0, 300.0, 8000.0):
            ev = post.metered_ev(lum)
            self.assertAlmostEqual(lum * post.exposure_scale(ev), post.EXPOSURE_KEY * 12.5 / 120.0, places=6)
        self.assertEqual(post.metered_ev(1e-12), post.EV_MIN)

    def test_jitter(self):
        js = np.array([post.jitter(i) for i in range(8)])
        self.assertTrue(np.all(np.abs(js) <= 0.5))
        self.assertEqual(len({tuple(j) for j in js}), 8)
        np.testing.assert_allclose(js.mean(0), 0.0, atol=0.08)
        self.assertEqual(post.jitter(3), post.jitter(11))

    def test_sky_irradiance_and_presets(self):
        from src.preview.scene import sky_params
        sky = sky_params("Afternoon")
        t = post.sky_terms(sky)
        sh = post.irradiance_sh(t)
        # Irradiance of an up-facing surface: the cosine-weighted integral of the sky dome
        d = post._fib_dirs(20000)
        up = d[d[:, 2] > 0]
        ref = (post.sky_radiance(up, t) * up[:, 2:3]).mean(0) * 2 * math.pi
        # (second-order SH ring a little at the sharp sky/ground edge of the horizon)
        np.testing.assert_allclose(post.irradiance([[0, 0, 1]], sh)[0], ref, rtol=0.08)
        self.assertGreater(post._luma(post.irradiance([[0, 0, 1]], sh))[0], 5000.0, "~10 klux of sky")
        evs = [post.preset_ev(sky_params(k)) for k in ("Midday", "Afternoon", "Morning", "Evening")]
        self.assertTrue(evs[0] > evs[1] > evs[3] and 12.0 < evs[1] < 16.0, evs)


class TestTerrainAO(unittest.TestCase):
    def test_cuttings_dark_open_ground_and_slopes_light(self):
        n, size = 256, 500.0
        flat = np.zeros((n, n), np.float32)
        ditch = flat.copy()
        ditch[:, 124:132] = -12.0                       # ~15 m wide, 12 m deep cutting along y
        ao = terrain_ao(ditch, size, px=n)
        self.assertLess(ao[128, 128], 0.8)
        self.assertGreater(ao[128, 20], 0.98)
        X = np.linspace(-1, 1, n, dtype=np.float32)[None, :].repeat(n, 0)
        self.assertGreater(terrain_ao(X * 150, size, px=n)[128, 128], 0.95, "an open slope is not occluded")
        self.assertEqual(terrain_ao(flat, size, px=128).shape, (128, 128))


class TestMaterialData(unittest.TestCase):
    def test_pbr_maps_from_material(self):
        from tests.asset_fixtures import build_tree
        from src.assets.catalog import AssetCatalog
        from src.preview.assets import material_maps, TextureCache
        tmp = tempfile.mkdtemp()
        try:
            install, user, project = build_tree(tmp)
            cat = AssetCatalog.from_folders(install, user, project).scan()
            mm = material_maps(cat, "patch_mat")
            self.assertTrue(mm.roughness.endswith("t_rock_b.png"))
            self.assertTrue(mm.ao.endswith("t_grass_b.dds") or mm.ao.endswith("t_grass_b.png"))
            self.assertIsNone(mm.metallic)
            self.assertEqual(mm.metallic_factor, 0.25)
            pk = TextureCache(cat.vfs).pack(mm)
            self.assertEqual(pk.shape[2], 4)
            # roughness = the luminance of the rock texture (a test mod overrides it with pure red)
            self.assertAlmostEqual(float(pk[..., 0].mean()), 0.299 * 255, delta=2)
            self.assertAlmostEqual(float(pk[..., 1].mean()), 0.25 * 255, delta=1)   # metallic factor
            self.assertIsNone(TextureCache(cat.vfs).pack(material_maps(cat, "m_line_white")))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


def trench_scene():
    """200 m flat terrain at 30 m with a 4 m deep, 5 m wide trench along x through the middle."""
    from src.preview.scene import build_preview_scene
    n, size = 257, 200.0
    hm = np.full((n, n), 30.0, np.float32)
    ys = np.linspace(0, size, n)
    hm[np.abs(ys - size / 2) < 2.5, :] = 26.0
    return build_preview_scene(hm, size, [], [], [], [], [], catalog=None), size


class TestPostGL(unittest.TestCase):
    def test_shader_tonemap_matches_numpy(self):
        ctx = gl_context(self)
        from src.preview.post import PostChain
        W = H = 8
        pc = PostChain(ctx, lambda prog, content: ctx.vertex_array(prog, content, skip_errors=True))
        rng = np.random.default_rng(1)
        hdr = np.exp(rng.uniform(-5, 4, (H, W, 3))) * rng.uniform(0.3, 1.0, (1, 1, 3))
        try:
            for mode in post.TONEMAPPERS:
                pc.begin(W, H)
                pc.main_fbo.clear(0, 0, 0, 1, depth=1.0)
                pc.direct.write(np.dstack([hdr, np.ones((H, W))]).astype("f2").tobytes())
                target = ctx.framebuffer(ctx.renderbuffer((W, H), 4))
                pc.finish(target, np.eye(4), np.eye(4), {"ao": False, "taa": False, "auto_exposure": False,
                                                         "ev": 0.0, "tonemap": mode}, ev_pre=14.0, dt=0.0)
                got = np.frombuffer(target.read(components=3), np.uint8).reshape(H, W, 3).astype(float)
                want = post.tonemap(hdr.astype("f2").astype(float).reshape(-1, 3), mode).reshape(H, W, 3) * 255
                self.assertLess(np.abs(got - want).max(), 3.0, mode)
                target.release()
        finally:
            pc.release()
            ctx.release()

    def test_nan_pixels_do_not_blow_out_auto_exposure(self):
        # A few NaN pixels (degenerate foliage normals) spread through the meter's mip average and
        # read as black, driving the exposure to EV_MIN and the image to white
        ctx = gl_context(self)
        from src.preview.post import PostChain
        W, H = 512, 256
        pc = PostChain(ctx, lambda prog, content: ctx.vertex_array(prog, content, skip_errors=True))
        target = ctx.framebuffer(ctx.renderbuffer((W, H), 4))
        try:
            evs = []
            for bad in (False, True):
                pc.ev_valid = False
                img = np.full((H, W, 3), 0.3)
                if bad:
                    img[5::24, 7::24] = np.nan
                for _ in range(10):
                    pc.begin(W, H)
                    pc.main_fbo.clear(0, 0, 0, 1, depth=0.9995)
                    pc.direct.write(np.dstack([img, np.ones((H, W))]).astype("f2").tobytes())
                    pc.finish(target, np.eye(4), np.eye(4), {"ao": False, "taa": True, "auto_exposure": True,
                                                             "ev": 0.0, "tonemap": "GT7"}, ev_pre=14.0, dt=0.1)
                evs.append(float(np.frombuffer(pc._ev[pc.frame % 2][0].read(), "f4")[0]))
            self.assertAlmostEqual(evs[1], evs[0], delta=0.1)
        finally:
            target.release()
            pc.release()
            ctx.release()

    def test_taa_keeps_a_still_image_sharp(self):
        # A camera 2 km from the origin, as in a real level: reprojecting through two float32
        # matrices drifted by a fraction of a pixel and blurred the history a little every frame
        ctx = gl_context(self)
        from src.preview import camera as cam_mod
        from src.preview.post import PostChain
        W, H = 1280, 16                 # the drift in pixels grows with the width
        cam = cam_mod.Camera(mode="fly", position=(1960.3, 727.3, 310.0), yaw=124.9, pitch=-4.0, fov=60)
        proj = cam.projection(W / H, 300.0, 4096.0)
        vp = proj @ cam.view()
        yy, xx = np.mgrid[0:H, 0:W]
        img = np.where((xx + yy) % 2 == 0, 4.0, 0.25)[..., None] * np.ones(3)
        pc = PostChain(ctx, lambda prog, content: ctx.vertex_array(prog, content, skip_errors=True))
        target = ctx.framebuffer(ctx.renderbuffer((W, H), 4))
        try:
            out = {}
            for taa in (False, True):
                for _ in range(40):  # (the sharpen after TAA is off: compare the resolve alone)
                    pc.begin(W, H)
                    pc.main_fbo.clear(0, 0, 0, 1, depth=0.9995)
                    pc.direct.write(np.dstack([img, np.ones((H, W))]).astype("f2").tobytes())
                    with mock.patch.object(post, "TAA_SHARPEN", 0.0):
                        pc.finish(target, proj, vp, {"ao": False, "taa": taa, "auto_exposure": False, "ev": 0.0,
                                                     "tonemap": "Neutral"}, ev_pre=14.0, dt=0.016)
                out[taa] = np.frombuffer(target.read(components=1), np.uint8).reshape(H, W).astype(float)
            contrast = {k: v[(xx + yy) % 2 == 0].mean() - v[(xx + yy) % 2 == 1].mean() for k, v in out.items()}
            self.assertGreater(contrast[True], 0.95 * contrast[False], contrast)
        finally:
            target.release()
            pc.release()
            ctx.release()

    def _renderer(self, ctx, scene):
        from src.preview.render import Renderer
        r = Renderer(ctx, None)
        r.set_scene(scene)
        return r

    def test_every_setting_renders(self):
        ctx = gl_context(self)
        from src.preview import camera as cam_mod
        sc, size = trench_scene()
        W, H = 96, 64
        fbo = ctx.framebuffer(ctx.renderbuffer((W, H), 4), ctx.depth_renderbuffer((W, H)))
        r = self._renderer(ctx, sc)
        try:
            c = cam_mod.Camera(center=(size / 2, size / 2, 30), distance=150, yaw=30, pitch=-30)
            seen = []
            for tm in post.TONEMAPPERS:
                for ao in (True, False):
                    for taa in (True, False):
                        for auto in (True, False):
                            r.settings = {"tonemap": tm, "ao": ao, "taa": taa, "auto_exposure": auto, "ev": 0.0}
                            r.render(c, W, H, fbo)
                            img = np.frombuffer(fbo.read(components=3), np.uint8)
                            self.assertGreater(img.std(), 5.0, (tm, ao, taa, auto))
                            seen.append(img.mean())
            self.assertGreater(np.ptp(seen), 1.0, "settings change the image")
            r.settings["ev"] = 1.0
            r.settings["auto_exposure"] = False
            r.render(c, W, H, fbo)
            brighter = np.frombuffer(fbo.read(components=3), np.uint8).mean()
            r.settings["ev"] = 0.0
            r.render(c, W, H, fbo)
            self.assertGreater(brighter, np.frombuffer(fbo.read(components=3), np.uint8).mean() + 5)
        finally:
            r.release()
            ctx.release()

    def test_ambient_occlusion_darkens_the_trench(self):
        ctx = gl_context(self)
        from src.preview import camera as cam_mod
        sc, size = trench_scene()
        W, H = 160, 160
        fbo = ctx.framebuffer(ctx.renderbuffer((W, H), 4), ctx.depth_renderbuffer((W, H)))
        r = self._renderer(ctx, sc)
        try:
            c = cam_mod.Camera(center=(size / 2, size / 2, 28), distance=40, yaw=90, pitch=-75)
            out = {}
            for ao in (True, False):
                r.settings = {"tonemap": "GT7", "ao": ao, "taa": False, "auto_exposure": False, "ev": 0.0}
                r.render(c, W, H, fbo)
                out[ao] = np.frombuffer(fbo.read(components=1), np.uint8).reshape(H, W).astype(float)
                if ao:
                    a = np.frombuffer(r.post.ao_blur.read(), np.float32).reshape(H // 2, W // 2, 2)[..., 0]
            self.assertLess(float(a.min()), 0.9, "the corners of the trench are occluded")
            self.assertGreater(float(np.median(a)), 0.97, "open ground is not")
            diff = out[False] - out[True]
            self.assertGreater(float(diff.max()), 2.0, "AO darkens the image there")
            self.assertGreater(float(diff.min()), -2.0, "and never brightens it")
            self.assertLess(float(np.median(np.abs(diff))), 1.0)
        finally:
            r.release()
            ctx.release()

    def test_taa_converges(self):
        ctx = gl_context(self)
        from src.preview import camera as cam_mod
        sc, size = trench_scene()
        W, H = 96, 96
        fbo = ctx.framebuffer(ctx.renderbuffer((W, H), 4), ctx.depth_renderbuffer((W, H)))
        r = self._renderer(ctx, sc)
        try:
            c = cam_mod.Camera(center=(size / 2, size / 2, 30), distance=120, yaw=10, pitch=-25)
            r.settings = {"tonemap": "GT7", "ao": True, "taa": True, "auto_exposure": False, "ev": 0.0}
            frames = []
            for k in range(24):
                r.render(c, W, H, fbo, now=k * 0.016)
                frames.append(np.frombuffer(fbo.read(components=3), np.uint8).astype(float))
            early = np.abs(frames[1] - frames[0]).mean()
            late = np.abs(frames[-1] - frames[-2]).mean()
            self.assertLess(late, 0.6)
            self.assertLessEqual(late, early + 1e-9)
            self.assertTrue(r.settling or r._settle == 0)
            self.assertEqual(r._settle, 0, "settled after the TAA frames")
        finally:
            r.release()
            ctx.release()


if __name__ == "__main__":
    unittest.main()
