"""Real preview (src/preview/): cameras, LOD, ribbons, grass, scene building and a GL smoke test."""
import math
import os
import unittest

import numpy as np

from src.core.backend import xp, to_cpu
from src.core.scene import TerrainEntity
from src.core.road_entity import RoadNetworkEntity
from src.core.foliage_entity import FoliageEntity
from src.core.ground_cover_entity import GroundCoverEntity
from src.preview import camera as cam_mod
from src.preview import lod
from src.preview.ribbons import decal_ribbon, decal_patch, meshroad_box, catmull_rom
from src.preview.lighting import horizon_shadow, sun_visibility
from tests.test_water import FixedTerrain

SIZE = 500.0
N = 257


def hills():
    yy, xx = np.mgrid[0:N, 0:N] / (N - 1)
    return (30 * np.sin(xx * 5) * np.cos(yy * 4) + 40).astype(np.float32)


def scene_entities():
    """A processed scene: hills, a manual A road (with a bridge-free profile), forest and ground cover."""
    root = TerrainEntity()
    root.set_property("Size", SIZE)
    root.set_property("Resolution", str(N))
    root.add_child(FixedTerrain(hills()))
    roads = RoadNetworkEntity()
    roads.set_property("Mode", "Manual Only")
    roads.set_manual_data({"roads": [{"cls": "A", "points": [[-200, -50], [200, 40]]}], "destinations": []})
    root.add_child(roads)
    gc = GroundCoverEntity()
    root.add_child(gc)
    fol = FoliageEntity()
    root.add_child(fol)
    hm, _ = root.process(xp.zeros((N, N), xp.float32), terrain_size=SIZE, input_version="PV")
    return np.asarray(to_cpu(hm), np.float32), roads, fol, gc


class _RealStub:
    """The RealViewport camera-sync methods without a GL widget."""
    def __init__(self):
        from src.ui.real_viewport import RealViewport
        self._R = RealViewport
        self.camera = cam_mod.Camera()
        self.fly = None

    def sync_from_editor(self, *a, **k):
        return self._R.sync_from_editor(self, *a, **k)

    def editor_camera(self, *a, **k):
        return self._R.editor_camera(self, *a, **k)

    def fly_toggled(self, on):
        self.fly = on

    def update(self):
        pass

    def height_at(self, x, y):
        return 0.0


class TestEditorCameraSync(unittest.TestCase):
    """The editor's VisPy turntable (z mirrored, TerrainViewport.CAMERA_FLIP) and the Real camera it is
    synced to are the same rigid camera: the views show the same picture, not mirror images."""
    S = 1000.0

    def _editor_camera(self, az, el, center=(40.0, 12.0, -70.0), distance=300.0):
        from vispy.scene.cameras import TurntableCamera
        from src.ui.viewport import TerrainViewport
        c = TurntableCamera(up='+y', elevation=el, azimuth=az, fov=45, distance=distance, center=center)
        c.flip = TerrainViewport.CAMERA_FLIP
        c._actual_distance = distance          # set by the projection once in a view
        c._update_camera_pos()
        return c

    def test_same_view_space_coordinates(self):
        rng = np.random.default_rng(1)
        P = np.column_stack([rng.uniform(-500, 500, 40), rng.uniform(0, 300, 40), rng.uniform(-500, 500, 40)])
        B = np.column_stack([P[:, 0] + self.S / 2, P[:, 2] + self.S / 2, P[:, 1], np.ones(len(P))])
        for az in range(-180, 180, 30):
            for el in (-30, 1, 10, 45, 80):         # outside 2..89: the exact copy is a fly camera
                c = self._editor_camera(az, el)
                local = np.array([c.transform.imap(p)[:3] for p in P])
                rv = _RealStub()
                rv.sync_from_editor(tuple(c.center), 300.0, az, el, self.S, fov=45.0, exact=True)
                view = (B @ rv.camera.view().T)[:, :3]
                np.testing.assert_allclose(view, local, atol=1e-6, err_msg=f"azimuth {az}, elevation {el}")
                self.assertEqual(rv.camera.fov, 45.0)
                self.assertEqual(rv.fly, not 2 <= el <= 89)

    def test_round_trip(self):
        for az in (-170.0, -45.0, 0.0, 45.0, 135.0):
            rv = _RealStub()
            rv.sync_from_editor((10.0, 5.0, -20.0), 250.0, az, 35.0, self.S)
            center, distance, az2, el2 = rv.editor_camera(self.S)
            np.testing.assert_allclose(center, (10.0, 5.0, -20.0), atol=1e-9)
            self.assertAlmostEqual(distance, 250.0)
            self.assertAlmostEqual(az2, az)
            self.assertAlmostEqual(el2, 35.0)

    def test_editor_pan_follows_the_screen(self):
        """viewport.py's hand-written pan moves the centre along the camera's screen right."""
        for az in range(-180, 180, 30):
            c = self._editor_camera(az, 40)
            a = math.radians(az)
            pan_right = np.array([math.sin(a), -math.cos(a)])          # x, z (z mirrored)
            r = np.array(c.transform.map([1, 0, 0])[:3]) - np.array(c.transform.map([0, 0, 0])[:3])
            np.testing.assert_allclose(pan_right, r[[0, 2]] / np.linalg.norm(r[[0, 2]]), atol=1e-9)


class TestCamera(unittest.TestCase):
    def test_view_projection_put_the_target_in_the_centre(self):
        c = cam_mod.Camera(center=(100, 200, 10), distance=50, yaw=30, pitch=-40)
        vp = c.projection(1.5) @ c.view()
        p = vp @ np.array([100, 200, 10, 1.0])
        self.assertTrue(np.allclose(p[:2] / p[3], 0, atol=1e-6))
        self.assertAlmostEqual(np.linalg.norm(c.eye() - np.array([100, 200, 10])), 50, places=6)
        self.assertGreater(c.eye()[2], 10, "pitch down: the eye is above the target")

    def test_eye_height_and_mode_switches(self):
        ground = lambda x, y: 0.1 * x  # noqa: E731
        c = cam_mod.Camera(center=(50, 50, 5), distance=40, yaw=90, pitch=-30)
        fwd = c.forward()
        c.to_fly(ground)
        self.assertEqual(c.mode, "fly")
        self.assertTrue(np.allclose(c.forward(), fwd), "switching keeps the view direction")
        c.eye_height = True
        c.move(10, 0, 5, ground)
        x, _y, z = c.position
        self.assertAlmostEqual(z, ground(x, 0) + cam_mod.EYE_HEIGHT, places=6)
        c.eye_height = False
        c.position = (0.0, 0.0, -10.0)
        c.move(0, 0, 0, ground)
        self.assertGreaterEqual(c.position[2], ground(0, 0) + 0.5, "never below the ground")
        c.to_orbit(ground)
        self.assertEqual(c.mode, "orbit")


class TestLod(unittest.TestCase):
    def test_beamng_detail_rule(self):
        sizes = [1000, 500, 250]
        px = np.array([2000, 1000, 600, 300, 100, 30, 20, 0.5])
        got = lod.choose_lod(px, sizes, billboard=25)
        self.assertEqual(list(got), [0, 0, 1, 2, 2, 2, lod.BILLBOARD, lod.CULLED])
        self.assertEqual(list(lod.choose_lod(np.array([5.0, 500.0]), [None])), [0, 0])

    def test_frustum_and_buckets(self):
        c = cam_mod.Camera(mode="fly", position=(0, 0, 2), yaw=0, pitch=0)
        vp = c.projection(1.0) @ c.view()
        planes = lod.frustum_planes(vp)
        pts = np.array([[0, 50, 2], [0, -50, 2], [500, 50, 2]], float)
        self.assertEqual(list(lod.visible(pts, 1.0, planes)), [True, False, False])
        far = np.array([[0, 8, 0], [0, 3000, 0]], float)      # ~419 px (detail 400) and ~1.2 px (impostor)
        b = lod.bucket(far, np.ones(2), 5.0, [400, 100], 25, c.eye(), vp, 720, c.fov)
        self.assertIn(0, b)
        self.assertIn(lod.BILLBOARD, b)
        self.assertEqual(list(b[0]), [0])
        self.assertEqual(list(b[lod.BILLBOARD]), [1])

    def test_objects_behind_the_camera_still_cast_shadows(self):
        # A tree behind a fly camera is culled from the view but inside the sun's shadow box
        c = cam_mod.Camera(mode="fly", position=(0, 0, 2), yaw=0, pitch=0)
        vp = c.projection(1.0) @ c.view()
        light = cam_mod.ortho(-100, 100, -100, 100, 10.0, 6000.0) @ cam_mod.look_at(
            np.array([0.0, 40.0, 0.0]) + np.array([0.3, -0.2, 0.93]) * 3000.0, (0.0, 40.0, 0.0), (0, 0, 1))
        pts = np.array([[0, 30, 0], [0, -15, 0], [3, 40, 0], [0, 900, 0]], float)
        args = (pts, np.ones(4), 5.0, [400, 100], 25, c.eye())
        seen = lod.bucket(*args, vp, 720, c.fov)
        casters = lod.bucket(*args, light, 720, c.fov)
        out = lod.with_casters(seen, casters)
        drawn = {lv: list(idx[:n]) for lv, (idx, n) in out.items()}
        shadow = sorted(i for idx, _n in out.values() for i in idx)
        self.assertEqual(sorted(i for v in drawn.values() for i in v), [0, 2, 3], "the view draws what it sees")
        self.assertEqual(shadow, [0, 1, 2, 3], "the tree behind still casts its shadow")
        for lv, (idx, n) in out.items():
            self.assertEqual(len(set(idx.tolist())), len(idx), "no instance twice")


class TestPreviewShots(unittest.TestCase):
    def test_bend_away_from_the_spawn_and_inside_the_map(self):
        from src.preview.snapshot import _bend
        t = np.linspace(0, 1, 200)[:, None]
        straight = np.hstack([100 + 800 * t, 500 + 0 * t])                       # spawn road
        ang = np.linspace(0, np.pi, 60)[:, None]
        hairpin_near = np.hstack([520 + 15 * np.cos(ang), 560 + 15 * np.sin(ang)])
        hairpin_far = np.hstack([700 + 20 * np.cos(ang), 800 + 20 * np.sin(ang)])
        hairpin_edge = np.hstack([500 + 10 * np.cos(ang), 30 + 10 * np.sin(ang)])
        b = _bend([straight, hairpin_near, hairpin_far, hairpin_edge], (500, 500), 200, 1000.0, 100)
        self.assertGreater(np.hypot(b[0] - 500, b[1] - 500), 200)
        self.assertTrue(np.all((b >= 100) & (b <= 900)))
        self.assertLess(np.hypot(b[0] - 700, b[1] - 810), 25, "the far hairpin")
        self.assertIsNone(_bend([], (0, 0), 10, 1000.0, 100))

    def test_shots(self):
        from src.preview.scene import build_preview_scene
        from src.preview.snapshot import level_shots
        hm, roads, fol, gc = scene_entities()
        sc = build_preview_scene(hm, SIZE, [roads], [], [], [], [], catalog=None)
        road = roads.network.roads[0]
        lines = [road.points + SIZE / 2]
        spawn = (road.points[len(road.points) // 2] + SIZE / 2).tolist() + [0.0]
        shots = level_shots(sc, spawn, (1.0, 0.0), lines)
        self.assertEqual(set(shots), {"spawn_aerial", "bend_aerial", "spawn"})
        eye = shots["spawn"].eye()
        self.assertAlmostEqual(eye[2], sc.drive_height(eye[0], eye[1]) + cam_mod.EYE_HEIGHT, delta=0.01)
        self.assertAlmostEqual(shots["spawn"].yaw, 90.0, delta=0.01, msg="looking along the road (east)")
        sun = np.asarray(sc.sky.sun_dir)
        for k in ("spawn_aerial", "bend_aerial"):
            f = shots[k].forward()
            self.assertLess(f[0] * sun[0] + f[1] * sun[1], 0.0, "the aerial views are not backlit")
            e = shots[k].eye()
            self.assertTrue(0 <= e[0] <= SIZE and 0 <= e[1] <= SIZE, "the camera is over the map")
        self.assertEqual(set(level_shots(sc)), {"spawn_aerial"})


class TestRibbons(unittest.TestCase):
    def test_decal_ribbon(self):
        nodes = [[0, 0, 5, 8], [50, 0, 5, 8], [100, 0, 5, 8]]
        ground = lambda xy: np.full(len(xy), 2.0)  # noqa: E731
        r = decal_ribbon({"nodes": nodes, "textureLength": 10}, ground)
        self.assertAlmostEqual(r.uvs[:, 1].max(), 10.0, places=3)
        self.assertAlmostEqual(r.uvs[:, 0].min(), 0.0)
        self.assertAlmostEqual(r.uvs[:, 0].max(), 1.0)
        self.assertAlmostEqual(np.ptp(r.positions[:, 1]), 8.0, places=4)
        self.assertTrue(np.allclose(r.positions[:, 2], 2.0 + 0.03, atol=1e-5), "draped on the terrain")
        over = decal_ribbon({"nodes": nodes, "textureLength": 10, "overObjects": True}, ground)
        self.assertTrue(np.allclose(over.positions[:, 2], 5.03, atol=1e-5), "over objects keeps the spline")
        self.assertLess(r.indices.max(), len(r.positions))
        fade = decal_ribbon({"nodes": nodes, "textureLength": 10, "startEndFade": [10, 10]}, ground)
        self.assertEqual(fade.alpha.min(), 0.0)
        self.assertEqual(fade.alpha.max(), 1.0)

    def test_spline_passes_through_nodes(self):
        nodes = np.array([[0, 0], [30, 10], [60, 0], [90, 20]], float)
        pts, param = catmull_rom(nodes, step=1.0)
        for i, n in enumerate(nodes):
            self.assertLess(np.min(np.linalg.norm(pts - n, axis=1)), 1e-6)

    def test_meshroad_box(self):
        box = meshroad_box({"nodes": [[0, 0, 10, 6, 1.5, 0, 0, 1], [40, 0, 10, 6, 1.5, 0, 0, 1]]})
        top, bottom = box.surfaces["top"][0], box.surfaces["bottom"][0]
        self.assertTrue(np.allclose(top[:, 2], 10.0))
        self.assertTrue(np.allclose(bottom[:, 2], 8.5))
        self.assertAlmostEqual(np.ptp(top[:, 1]), 6.0, places=4)
        for name, (pos, nrm, _uv, idx) in box.surfaces.items():
            t = pos[idx]
            facing = np.einsum("ij,ij->i", np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), nrm[idx[:, 0]])
            self.assertTrue(np.all(facing > 0), f"{name} triangles face their normals")


class TestDecalPatch(unittest.TestCase):
    def test_square_on_the_tangent_with_the_atlas_rectangle(self):
        inst = {"position": [10.0, 20.0, 5.0], "normal": [0.0, 0.0, 1.0], "tangent": [0.0, 1.0, 0.0], "size": 2.0,
                "uv": [0.5, 0.0, 0.5, 0.5]}
        rib = decal_patch(inst, lambda xy: np.full(len(xy), 7.0))
        p, uv = rib.positions, rib.uvs
        np.testing.assert_allclose([p[:, 0].min(), p[:, 0].max(), p[:, 1].min(), p[:, 1].max()],
                                   [9.0, 11.0, 19.0, 21.0], atol=1e-5)
        self.assertTrue(np.all(p[:, 2] > 7.0) and np.all(p[:, 2] < 7.1), "draped, slightly lifted")
        np.testing.assert_allclose([uv[:, 0].min(), uv[:, 0].max(), uv[:, 1].min(), uv[:, 1].max()],
                                   [0.5, 1.0, 0.0, 0.5], atol=1e-6)
        # u runs along the tangent (+y here)
        lo, hi = uv[:, 0] < 0.51, uv[:, 0] > 0.99
        self.assertLess(p[lo, 1].mean(), p[hi, 1].mean())
        self.assertEqual(rib.indices.max(), len(p) - 1)


class TestLighting(unittest.TestCase):
    def test_wall_casts_a_shadow_away_from_the_sun(self):
        h = np.zeros((128, 128), np.float32)
        h[:, 60:64] = 40.0                                     # a north-south wall
        sun = (math.cos(math.radians(20)), 0.0, math.sin(math.radians(20)))   # low sun in the east (+x)
        shadow_z = horizon_shadow(h, 127.0, sun, px=128)
        lit = sun_visibility(shadow_z, h)
        self.assertLess(lit[64, 40], 0.2, "west of the wall is in shadow")
        self.assertGreater(lit[64, 90], 0.9, "east of the wall is lit")
        # 50 m behind the wall the shadow line is ~40 - 50 tan(20 deg) = 22 m up: the ground there is
        # shaded, a bridge deck 30 m up is in the sun
        self.assertLess(sun_visibility(shadow_z[64, 10], 0.0), 0.2)
        self.assertGreater(sun_visibility(shadow_z[64, 10], 30.0), 0.9)
        self.assertLess(sun_visibility(shadow_z[64, 58], 5.0), 0.2, "close behind the wall stays dark")


class TestGrass(unittest.TestCase):
    def terrain(self):
        from src.preview.scene import Terrain, TerrainMat
        n = 101
        layers = np.zeros((n, n), np.uint8)
        layers[:, 50:] = 1
        return Terrain(100.0, np.zeros((n, n), np.float32), layers, [TerrainMat("Dirt"), TerrainMat("Grass")],
                       np.zeros((8, 8, 3), np.uint8), np.zeros((8, 8), np.uint8))

    def cover(self):
        return {"material": "m_grass", "radius": 30, "maxElements": int(2.0 * math.pi * 30 * 30), "gridSize": 8,
                "seed": 3, "Types": [{"layer": "Grass", "probability": 1, "sizeMin": 0.2, "sizeMax": 0.4,
                                      "billboardUVs": [0, 0, 1, 0.5]}]}

    def test_only_on_the_layer_material_at_the_density(self):
        from src.preview.grass import scatter
        t = self.terrain()
        b = scatter([self.cover()], t, (50, 50, 0))[0]
        self.assertTrue(np.all(b.pos[:, 0] >= 49.5), "grass only on the Grass half")
        area = math.pi * 30 * 30 / 2
        self.assertAlmostEqual(len(b.pos) / area, 2.0, delta=0.3)
        self.assertTrue(np.all((b.size[:, 1] >= 0.2) & (b.size[:, 1] <= 0.4)))
        self.assertTrue(np.allclose(b.size[:, 0], b.size[:, 1] * 2.0), "width from the atlas rect aspect")

    def test_deterministic_as_the_camera_moves(self):
        from src.preview.grass import scatter
        t = self.terrain()
        a = scatter([self.cover()], t, (60, 50, 0))[0].pos
        b = scatter([self.cover()], t, (66, 50, 0))[0].pos
        # blades in the overlap of both discs are identical
        def inside(p):
            return p[(np.hypot(p[:, 0] - 63, p[:, 1] - 50) < 15)]
        pa, pb = inside(a), inside(b)
        self.assertGreater(len(pa), 50)
        self.assertEqual(sorted(map(tuple, np.round(pa, 4))), sorted(map(tuple, np.round(pb, 4))))


class TestPreviewScene(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hm, cls.roads, cls.fol, cls.gc = scene_entities()

    def build(self, **kw):
        from src.preview.scene import build_preview_scene
        return build_preview_scene(self.hm, SIZE, [self.roads], [self.fol], [self.gc], [], [], catalog=None, **kw)

    def test_uses_the_exporters_data(self):
        from src.exporters.beamng import terrain_layer_map, forest_instances
        sc = self.build()
        layers, names = terrain_layer_map([self.roads], N, "Grass", [self.gc], size=SIZE)
        self.assertTrue(np.array_equal(sc.terrain.layers, layers))
        self.assertEqual([m.name for m in sc.terrain.materials], names)
        self.assertEqual(sc.terrain.base_rgb.shape[2], 3)
        prios = [int(d.get("renderPriority", 10)) for d in sc.decals]
        self.assertEqual(prios, sorted(prios, reverse=True), "lower renderPriority drawn last (on top)")
        self.assertTrue(any(d["material"] == self.roads.class_params()["A"].decal_material for d in sc.decals))
        fi = forest_instances([self.fol], sc.terrain.world_heights, SIZE, 0.15, None)
        got = {i.ref: len(i.pos) for i in sc.instances}
        self.assertEqual(got, {k: len(v[0]) for k, v in fi.items()})
        self.assertTrue(sc.instances, "the default foliage places trees")
        # BeamNG frame: instances inside the terrain, origin at the corner
        allp = np.vstack([i.pos for i in sc.instances])
        self.assertTrue(allp[:, :2].min() >= -1 and allp[:, :2].max() <= SIZE + 1)

    def test_unchanged_parts_are_reused(self):
        sc = self.build()
        again = self.build(previous=sc)
        self.assertIs(again.terrain, sc.terrain)
        self.assertIs(again._part_foliage, sc._part_foliage)
        sky = self.build(previous=sc, sky="Evening")
        self.assertIs(sky.terrain, sc.terrain, "the sky doesn't rebuild the terrain")
        self.assertNotEqual(sky.sky.sun_dir, sc.sky.sun_dir)

    def test_drive_height_on_bridge_decks(self):
        from src.preview.scene import PreviewScene, deck_heights
        sc = self.build()
        deck = {"nodes": [[100, 250, 120, 8, 1.5, 0, 0, 1], [400, 250, 120, 8, 1.5, 0, 0, 1]]}
        ps = PreviewScene(size=SIZE, terrain=sc.terrain)
        ps.deck_map = deck_heights([deck], sc.terrain)
        self.assertAlmostEqual(ps.drive_height(250, 250), 120.0, delta=0.05)
        self.assertAlmostEqual(ps.drive_height(250, 50), float(sc.terrain.height_at(250, 50)), places=4)


class TestColladaLods(unittest.TestCase):
    def test_every_lod_and_billboard(self):
        from tests.asset_fixtures import make_dae
        from src.assets.collada import parse_collada_lods, parse_collada
        data = make_dae(lods=((200, 2.0), (50, 1.0)))
        lods, bb = parse_collada_lods(data)
        self.assertEqual([d for d, _ in lods], [200, 50])
        self.assertIsNone(bb)
        self.assertAlmostEqual(float(np.ptp(lods[0][1].parts[0].positions[:, 0])), 2.0, places=4)
        self.assertEqual(parse_collada(data, "lowest").lod, 50)
        tree = data.decode() if isinstance(data, bytes) else data
        tree = tree.replace('<node id="start01"', '<node id="bb_autobillboard25" name="bb_autobillboard25"/>'
                                                  '<node id="start01"', 1)
        self.assertEqual(parse_collada_lods(tree.encode())[1], 25)


class TestRenderSmoke(unittest.TestCase):
    """Renders a small scene in a standalone GL 3.3 context (skipped without GL)."""

    def test_render(self):
        try:
            import moderngl
            ctx = moderngl.create_standalone_context(require=330)
        except Exception as e:
            self.skipTest(f"no OpenGL 3.3: {e}")
        from src.preview.render import Renderer
        from src.preview.scene import build_preview_scene
        hm, roads, fol, gc = scene_entities()
        sc = build_preview_scene(hm, SIZE, [roads], [fol], [gc], [], [], catalog=None)
        W = H = 160
        fbo = ctx.framebuffer(ctx.renderbuffer((W, H), 4), ctx.depth_renderbuffer((W, H)))
        r = Renderer(ctx, None)
        try:
            r.set_scene(sc)
            c = cam_mod.Camera(center=(SIZE / 2, SIZE / 2, 40), distance=700, yaw=0, pitch=-35)
            r.render(c, W, H, fbo)
            img = np.frombuffer(fbo.read(components=3), np.uint8).reshape(H, W, 3)[::-1]
            top, mid = img[:10].reshape(-1, 3).mean(0), img[70:100, 50:110].reshape(-1, 3).mean(0)
            self.assertGreater(top[2], top[0], "sky at the top is blue")
            self.assertGreater(np.abs(top - mid).sum(), 30, "terrain in the middle differs from the sky")
            self.assertGreater(mid[1], mid[2], "grassy terrain")
            self.assertGreater(r.stats["triangles"], 2 * (N - 1) ** 2 - 1)
            r.show["roads"] = False
            r.render(c, W, H, fbo)
            no_roads = np.frombuffer(fbo.read(components=3), np.uint8).reshape(H, W, 3)[::-1]
            self.assertGreater(np.abs(img.astype(int) - no_roads).sum(), 0, "road decals drawn")
        finally:
            r.release()
            ctx.release()


class TestStudio(unittest.TestCase):
    """The Tree Editor's Real view: an in-memory tree on a studio plot."""

    def _model(self):
        from src.trees import library as lib
        from src.trees.mesh import build_model
        tree = lib.new_tree("studio_oak", "oak", variants=1, seed=3)
        return tree, build_model(tree, lib.variant_seed(tree, 0))

    def test_tree_shape(self):
        from src.preview import studio
        tree, model = self._model()
        sd = studio.tree_shape(model, tree, None, "tree-editor:1")
        self.assertIsNone(sd.error)
        self.assertEqual([d for d, _ in sd.lods], [d for d, _ in model.lods])
        self.assertEqual(sd.billboard, model.billboard)
        for (_d, groups), (_s, meshes) in zip(sd.lods, model.lods):
            by_mat = {m.material: m for m in meshes}
            for g in groups:
                m = by_mat[g.material]
                self.assertEqual(len(g.positions), 3 * len(m.faces))     # triangle lists, like dae shapes
                f0 = int(m.faces[0][0])
                np.testing.assert_allclose(g.uvs[0], [m.uvs[f0][0], 1.0 - m.uvs[f0][1]], atol=1e-6)
        self.assertAlmostEqual(float(sd.bounds[1][2]), float(model.bounds()[1][2]), places=3)
        sc = studio.studio_scene("tree-editor:1", studio.plot_terrain(None), human_at=5.0)
        self.assertEqual([i.ref for i in sc.instances], ["tree-editor:1", studio.HUMAN])
        np.testing.assert_allclose(sc.instances[0].pos[0], [studio.PLOT_SIZE / 2] * 2 + [0.0])

    def test_render_in_memory_tree(self):
        try:
            import moderngl
            ctx = moderngl.create_standalone_context(require=330)
        except Exception as e:
            self.skipTest(f"no OpenGL 3.3: {e}")
        import time
        from src.preview import studio
        from src.preview.render import Renderer
        tree, model = self._model()
        W = H = 160
        fbo = ctx.framebuffer(ctx.renderbuffer((W, H), 4), ctx.depth_renderbuffer((W, H)))
        r = Renderer(ctx, None)
        try:
            ref = "tree-editor:1"
            r.shape_sources[ref] = lambda: studio.tree_shape(model, tree, None, ref)
            S = studio.PLOT_SIZE
            c = cam_mod.Camera(center=(S / 2, S / 2, model.height * 0.5), distance=model.height * 2.0, yaw=0,
                               pitch=-3)
            r.set_scene(studio.studio_scene(ref, studio.plot_terrain(None)))
            t0 = time.time()
            while (r.busy or ref not in r._shapes) and time.time() - t0 < 20:
                r.render(c, W, H, fbo)
                time.sleep(0.02)
            r.render(c, W, H, fbo)
            self.assertIn(ref, r._shapes)
            with_tree = r.stats["triangles"]
            self.assertGreater(with_tree, 2 * 32 * 32)          # more than the plot's own triangles
            r.drop_shape(ref)
            self.assertNotIn(ref, r._shapes)
            self.assertNotIn(ref, r.shape_sources)
            r.render(c, W, H, fbo)
            self.assertLess(r.stats["triangles"], with_tree)
        finally:
            r.release()
            ctx.release()


if __name__ == "__main__":
    unittest.main()
