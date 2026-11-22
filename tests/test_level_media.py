"""Level media: hand-picked level pictures and spawn points for Create BeamNG Level."""
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PIL import Image

from src.core.level_media import (LevelMedia, Shot, Spawn, fit_image, spawn_object_names, camera_to_dict,
                                  camera_from_dict, jpeg_bytes)
from src.exporters.beamng_level import create_level, NewLevelOptions
from tests.test_new_level import TestNewLevel, SIZE, load, ndjson, has_gl


def _img(color, size=(800, 600)):
    return Image.new("RGB", size, color)


def _pixel(path):
    with Image.open(path) as im:
        return im.convert("RGB").getpixel((im.width // 2, im.height // 2))


class TestLevelMediaModel(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def media(self):
        from src.preview.camera import Camera
        m = LevelMedia()
        a = Shot(camera=camera_to_dict(Camera(mode="fly", position=(10, 20, 30), yaw=45.0, fov=50.0)))
        b = Shot(camera=None, rerender=False)
        m.previews += [a, b]
        m.set_image(a, _img((200, 0, 0)))
        m.set_image(b, _img((0, 200, 0), (1920, 1080)))
        sp = Spawn(name="Docks", x=100.0, y=200.0, heading=90.0, shot=Shot(camera=None, rerender=False))
        m.spawns += [Spawn(name="Town", x=1, y=2, heading=3), sp]
        m.set_image(sp.shot, _img((0, 0, 200)))
        return m

    def test_fit_image(self):
        out = fit_image(_img((1, 2, 3), (1920, 1080)))
        self.assertEqual(out.size, (800, 600))
        tall = Image.new("RGB", (600, 1200), (0, 0, 0))
        tall.paste((255, 255, 255), (0, 375, 600, 825))       # the centre 600x450 is white
        out = fit_image(tall)
        self.assertEqual(out.size, (800, 600))
        self.assertGreater(min(out.getpixel((5, 5))), 240)    # cropped top and bottom away

    def test_data_round_trip(self):
        m = self.media()
        m2 = LevelMedia.from_data(json.loads(json.dumps(m.to_data())), m.images)
        self.assertEqual(m2.to_data(), m.to_data())
        cam = camera_from_dict(m2.previews[0].camera)
        self.assertEqual((cam.mode, tuple(cam.position), cam.yaw, cam.fov), ("fly", (10.0, 20.0, 30.0), 45.0, 50.0))
        self.assertTrue(m2.previews[0].renders())
        self.assertFalse(m2.previews[1].renders())
        self.assertEqual(m2.image(m2.previews[1]).size, (800, 600))

    def test_object_names(self):
        sp = [Spawn(name="A"), Spawn(name="Gas Station"), Spawn(name="gas station"), Spawn(name="")]
        self.assertEqual(spawn_object_names(sp),
                         ["spawn_default", "spawn_gas_station", "spawn_gas_station_2", "spawn_spawn"])

    def test_project_save_and_load(self):
        from src.core.scene import TerrainEntity
        from src.core.project import ProjectManager
        root = TerrainEntity()
        root.level_media = self.media()
        pm = ProjectManager()
        path = os.path.join(self.tmp, "P")
        ok, msg = pm.save_project(root, path)
        self.assertTrue(ok, msg)
        files = sorted(os.listdir(os.path.join(path, "level_media")))
        self.assertEqual(len(files), 3)
        loaded, msg = pm.load_project(os.path.join(path, "P.terrano"))
        self.assertIsNotNone(loaded, msg)
        lm = loaded.level_media
        self.assertEqual(lm.to_data(), root.level_media.to_data())
        self.assertEqual(lm.images, root.level_media.images)
        # an unreferenced image is removed on the next save
        root.level_media.previews.pop(0)
        pm.save_project(root, path)
        self.assertEqual(len(os.listdir(os.path.join(path, "level_media"))), 2)

    def test_undo(self):
        from PyQt6.QtGui import QUndoStack
        from src.core.commands import EditLevelMediaCommand
        from src.core.scene import TerrainEntity
        root = TerrainEntity()
        stack = QUndoStack()
        fired = []
        root.media_changed.connect(lambda: fired.append(1))
        before = root.level_media.snapshot()
        root.level_media.spawns.append(Spawn(name="X", x=5))
        stack.push(EditLevelMediaCommand(root, before, root.level_media.snapshot()))
        # two drags sharing a group token merge into one step
        token = object()
        for x in (6.0, 7.0):
            b = root.level_media.snapshot()
            root.level_media.spawns[0].x = x
            stack.push(EditLevelMediaCommand(root, b, root.level_media.snapshot(), group=token))
        self.assertEqual(stack.count(), 2)
        stack.undo()
        self.assertEqual(root.level_media.spawns[0].x, 5.0)
        stack.undo()
        self.assertEqual(root.level_media.spawns, [])
        stack.redo()
        self.assertEqual(root.level_media.spawns[0].name, "X")
        self.assertTrue(fired)


class TestLevelMediaExport(unittest.TestCase):
    setUp = TestNewLevel.setUp
    tearDown = TestNewLevel.tearDown
    scene = TestNewLevel.scene

    def _fake_render(self, calls):
        def render(scene, cameras, catalog=None, progress=None, **kw):
            calls.append(dict(cameras))
            return {k: _img((250, 250, 0)) for k in cameras}, True
        return render

    def test_spawns_and_pictures(self):
        from src.preview.camera import Camera
        root, hm, roads, fol, gc, rs = self.scene()
        m = LevelMedia()
        rendered = Shot(camera=camera_to_dict(Camera(center=(500, 500, 20), distance=150)))
        kept = Shot(camera=camera_to_dict(Camera()), rerender=False)
        imported = Shot(camera=None, rerender=False)
        m.previews = [imported, rendered, kept]
        m.set_image(imported, _img((0, 200, 0), (1920, 1080)))
        m.set_image(rendered, _img((10, 10, 10)))
        m.set_image(kept, _img((0, 0, 220)))
        # on the road (x 500 = the road's middle at world x 0, y 550 = world z 50) and off it
        town = Spawn(name="Town Centre", x=500.0, y=550.0, heading=90.0)
        field = Spawn(name="Field", x=200.0, y=800.0, heading=180.0, shot=Shot(camera=None, rerender=False))
        m.spawns = [town, field]
        m.set_image(field.shot, _img((200, 0, 200)))
        levels = os.path.join(self.tmp, "levels")
        opts = NewLevelOptions(level_id="media", levels_dir=levels, project_dir=self.project, media=m)
        calls = []
        with mock.patch("src.preview.snapshot.render_shots", side_effect=self._fake_render(calls)):
            ok, msg, d = create_level(self.cat, opts, hm, SIZE, root, [roads], None, [fol], [gc], [], [rs])
        self.assertTrue(ok, msg)
        info = load(d, "info.json")
        self.assertEqual(info["previews"], ["media_preview0.jpg", "media_preview1.jpg", "media_preview2.jpg"])
        self.assertEqual(info["defaultSpawnPointName"], "spawn_default")
        self.assertEqual([(s["objectname"], s["translationId"], s["preview"]) for s in info["spawnPoints"]],
                         [("spawn_default", "Town Centre", "spawn_default_preview.jpg"),
                          ("spawn_field", "Field", "spawn_field_preview.jpg")])
        # one render call: the re-rendered preview and the automatic spawn picture, nothing else
        self.assertEqual(len(calls), 1)
        self.assertEqual(set(calls[0]), {"media_preview1.jpg", "spawn_default_preview.jpg"})
        self.assertEqual(_pixel(os.path.join(d, "media_preview0.jpg"))[1] > 150, True)     # imported (green)
        self.assertGreater(_pixel(os.path.join(d, "media_preview1.jpg"))[0], 200)         # rendered (yellow)
        self.assertGreater(_pixel(os.path.join(d, "media_preview2.jpg"))[2], 180)         # kept (blue)
        self.assertGreater(_pixel(os.path.join(d, "spawn_field_preview.jpg"))[2], 150)    # imported (purple)
        for f in info["previews"]:
            with Image.open(os.path.join(d, f)) as im:
                self.assertEqual(im.size, (800, 600))
        spheres = ndjson(os.path.join(d, "main", "MissionGroup", "PlayerDropPoints", "items.level.json"))
        self.assertEqual([s["name"] for s in spheres], ["spawn_default", "spawn_field"])
        a, b = spheres
        self.assertAlmostEqual(a["position"][0], 500.0, places=3)
        self.assertAlmostEqual(a["position"][1], 550.0, places=3)
        rd = roads.network.roads[0]
        i = int(np.argmin(np.hypot(*(rd.points - np.array([0.0, 50.0])).T)))
        self.assertAlmostEqual(a["position"][2], float(rd.heights[i]) + 0.8, places=2)      # on the road
        # heading 90 = facing east: the forward (Y) row is (1, 0, 0)
        np.testing.assert_allclose(a["rotationMatrix"][3:6], [1, 0, 0], atol=1e-6)
        np.testing.assert_allclose(b["rotationMatrix"][3:6], [0, -1, 0], atol=1e-6)
        from src.core.foliage import bilinear_heights
        h = float(bilinear_heights(hm, np.array([[200.0 - SIZE / 2, 800.0 - SIZE / 2]]), SIZE)[0])
        self.assertAlmostEqual(b["position"][2], h + 1.0, places=2)

    def test_automatic_without_media(self):
        root, hm, roads, fol, gc, rs = self.scene()
        calls = []
        opts = NewLevelOptions(level_id="auto", levels_dir=os.path.join(self.tmp, "levels"), media=LevelMedia())
        with mock.patch("src.preview.snapshot.render_shots", side_effect=self._fake_render(calls)):
            ok, msg, d = create_level(self.cat, opts, hm, SIZE, root, [roads], None, [fol], [gc], [], [rs])
        self.assertTrue(ok, msg)
        info = load(d, "info.json")
        self.assertEqual(set(calls[0]), {"auto_preview0.jpg", "auto_preview1.jpg", "spawn_default_preview.jpg"})
        self.assertEqual(info["previews"], ["auto_preview0.jpg", "auto_preview1.jpg"])
        self.assertEqual([s["objectname"] for s in info["spawnPoints"]], ["spawn_default"])

    def test_stored_pictures_without_gl(self):
        root, hm, roads, fol, gc, rs = self.scene()
        from src.preview.camera import Camera
        m = LevelMedia()
        shot = Shot(camera=camera_to_dict(Camera()))
        m.previews = [shot]
        m.set_image(shot, _img((0, 0, 220)))
        m.spawns = [Spawn(name="A", x=500, y=500)]           # automatic picture: falls back to the preview
        opts = NewLevelOptions(level_id="nogl", levels_dir=os.path.join(self.tmp, "levels"), media=m)
        with mock.patch("src.preview.snapshot.render_shots", side_effect=RuntimeError("no OpenGL 3.3")):
            ok, msg, d = create_level(self.cat, opts, hm, SIZE, root, [roads], None, [fol], [gc], [], [rs])
        self.assertTrue(ok, msg)
        info = load(d, "info.json")
        self.assertEqual(info["previews"], ["nogl_preview0.jpg"])
        self.assertGreater(_pixel(os.path.join(d, "nogl_preview0.jpg"))[2], 180)
        self.assertEqual(info["spawnPoints"][0]["preview"], "nogl_preview0.jpg")
        self.assertTrue(any("stored pictures" in w for w in opts.warnings), opts.warnings)

    def test_spawn_outside_map_warns(self):
        root, hm, roads, fol, gc, rs = self.scene()
        m = LevelMedia()
        m.spawns = [Spawn(name="Away", x=-50.0, y=500.0)]
        opts = NewLevelOptions(level_id="edge", levels_dir=os.path.join(self.tmp, "levels"), media=m)
        with mock.patch("src.preview.snapshot.render_shots", side_effect=self._fake_render([])):
            ok, msg, d = create_level(self.cat, opts, hm, SIZE, root, [roads], None, [fol], [gc], [], [rs])
        self.assertTrue(ok, msg)
        self.assertIn("outside the map", msg)
        sphere = ndjson(os.path.join(d, "main", "MissionGroup", "PlayerDropPoints", "items.level.json"))[0]
        self.assertAlmostEqual(sphere["position"][0], 0.0, places=3)


@unittest.skipUnless(has_gl(), "needs OpenGL 3.3")
class TestRenderStill(unittest.TestCase):
    def test_render_still(self):
        import moderngl
        from src.preview.scene import build_preview_scene
        from src.preview.render import Renderer
        from src.preview.snapshot import render_still
        from src.preview.camera import Camera
        n, size = 65, 500.0
        X, Z = np.meshgrid(np.linspace(0, 1, n), np.linspace(0, 1, n))
        hm = (30.0 * np.sin(X * 6) * np.cos(Z * 4)).astype(np.float32)
        scene = build_preview_scene(hm, size, [], [], [], [], [])
        ctx = moderngl.create_standalone_context(require=330)
        fbo = ctx.framebuffer(ctx.renderbuffer((160, 120), 4), ctx.depth_renderbuffer((160, 120)))
        r = Renderer(ctx, None)
        try:
            r.set_scene(scene)
            img, _now, ok = render_still(r, ctx, Camera(center=(250, 250, 0), distance=400), 160, 120, fbo)
        finally:
            r.release()
            fbo.release()
            ctx.release()
        self.assertTrue(ok)
        self.assertEqual(img.size, (160, 120))
        self.assertGreater(np.asarray(img).mean(), 10)


class TestLevelMediaPanel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_panel_edits_and_undo(self):
        from src.ui.editor_window import EditorWindow
        ed = EditorWindow()
        try:
            panel = ed.level_media_panel
            media = lambda: ed.root_terrain.level_media
            panel.import_preview(_img((0, 255, 0), (1000, 500)))
            panel.import_preview(_img((255, 0, 0)))
            self.assertEqual(len(media().previews), 2)
            self.assertEqual(panel.previews.count(), 2)
            first = media().previews[0].id
            panel.previews.setCurrentRow(1)
            panel._move_preview(-1)
            self.assertEqual(media().previews[1].id, first)
            panel.add_spawn_at(100, 200, 45, name="Pier")
            panel.spawns.setCurrentRow(0)
            panel.import_spawn_picture(_img((0, 0, 255)))
            self.assertIsNotNone(media().spawns[0].shot)
            panel.name_edit.setText("Old Pier")
            panel._rename_spawn()
            self.assertEqual(media().spawns[0].name, "Old Pier")
            panel.x_field.setValue(300.0)
            self.assertEqual(media().spawns[0].x, 300.0)
            panel.auto_spawn_picture()
            self.assertIsNone(media().spawns[0].shot)
            self.assertEqual(len(media().images), 2)       # the spawn's imported picture was dropped
            n = ed.undo_stack.count()
            for _ in range(n):
                ed.undo_stack.undo()
            self.assertTrue(media().is_empty())
            self.assertEqual(panel.previews.count(), 0)
            ed.undo_stack.redo()
            self.assertEqual(len(media().previews), 1)
            from src.ui.panels.level_media_panel import LevelMediaPanel
            self.assertIn("1 picture", LevelMediaPanel.summary(media()))
        finally:
            ed.project_manager.is_dirty = False
            ed.close()


if __name__ == "__main__":
    unittest.main()
