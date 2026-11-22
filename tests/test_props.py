"""Props node: hand-placed objects (shapes, prefabs, lot templates, forest items) at exact spots."""
import json
import os
import shutil
import tempfile
import types
import unittest

import numpy as np

from src.core.backend import to_cpu, to_device
from src.core.buildings import facing_yaw, _Planner
from src.core.props_entity import PropsEntity
from src.core.scene import TerrainEntity, EntityType
from src.core.serializer import SceneSerializer

SIZE = 400.0
N = 201                    # 2 m cells
SHAPE = "/art/shapes/test/sign.dae"


def slope(grade=0.2):
    c = np.linspace(-SIZE / 2, SIZE / 2, N)
    x, _z = np.meshgrid(c, c)
    return (x * grade + 50.0).astype(np.float32)


def run(ent, hm):
    out, _v = ent.process(to_device(hm.copy()), terrain_size=SIZE, input_version="v0")
    return np.array(to_cpu(out))


def props(*items, **node):
    ent = PropsEntity()
    for k, v in node.items():
        ent.set_property(k, v)
    ent.set_manual_data({"props": [dict({"yaw": 0.0, "scale": 1.0, "z_offset": 0.0}, **p) for p in items]})
    return ent


class TestPlacement(unittest.TestCase):
    def test_shape_at_its_spot_on_the_ground_terrain_untouched(self):
        hm = slope()
        ent = props({"asset": SHAPE, "pos": [10.0, -20.0], "yaw": 30.0, "z_offset": 0.5})
        out = run(ent, hm)
        np.testing.assert_array_equal(out, hm)            # single shapes aren't levelled by default
        self.assertEqual(len(ent.lots), 1)
        lot = ent.lots.lots[0]
        np.testing.assert_allclose(lot.origin, [10.0, -20.0])
        self.assertAlmostEqual(lot.z, 10.0 * 0.2 + 50.0, places=3)
        self.assertAlmostEqual(lot.yaw, np.radians(30.0))
        self.assertEqual(lot.zone, "prop")
        self.assertEqual(lot.z_offset, 0.5)
        self.assertEqual(ent.levelled, [])

    def test_lot_template_gets_a_flat_pad(self):
        hm = slope(0.05)
        ent = props({"asset": "us_barn", "pos": [0.0, 0.0]})
        out = run(ent, hm)
        self.assertEqual(ent.levelled, [0])
        lot = ent.lots.lots[0]
        planner = _Planner(out, SIZE, ent.params(), [])
        rows, cols, _x, _y = planner._pixels(lot.origin, lot.yaw, lot.footprint, 0.0)
        np.testing.assert_allclose(out[rows, cols], lot.z, atol=1e-3)
        self.assertGreater(np.abs(out - hm).max(), 0.3)
        # Off: nothing is graded
        ent.set_property("Level Ground", "Off")
        np.testing.assert_array_equal(run(ent, hm), hm)

    def test_level_all_and_scale(self):
        hm = slope(0.1)
        ent = props({"asset": SHAPE, "pos": [0.0, 0.0], "scale": 2.0}, **{"Level Ground": "All"})
        out = run(ent, hm)
        self.assertEqual(ent.levelled, [0])
        x0, y0, x1, y1 = ent.lots.lots[0].footprint
        self.assertAlmostEqual(x1 - x0, 16.0)             # 8 m unknown-shape default x 2
        self.assertGreater(np.abs(out - hm).max(), 0.1)

    def test_faces_the_nearest_road(self):
        hm = slope(0.0)
        ent = props({"asset": SHAPE, "pos": [0.0, 0.0], "yaw": 0.0}, {"asset": SHAPE, "pos": [-150.0, 0.0]})
        planner = _Planner(hm, SIZE, ent.params(), [])
        planner.roads = [types.SimpleNamespace(pts=np.array([[10.0, z] for z in np.arange(-100, 101, 2.0)]))]
        lots, _lv, _w = ent.plan(planner, hm, SIZE)
        front = np.array([-np.sin(lots[0].yaw), np.cos(lots[0].yaw)])
        np.testing.assert_allclose(front, [1.0, 0.0], atol=1e-9)      # turned towards the road at x = 10
        self.assertAlmostEqual(lots[0].yaw, facing_yaw([10.0, 0.0]))
        self.assertEqual(lots[1].yaw, 0.0)                            # beyond Face Road Within
        ent.set_property("Face Nearest Road", False)
        lots, _lv, _w = ent.plan(planner, hm, SIZE)
        self.assertEqual(lots[0].yaw, 0.0)

    def test_unknown_asset_warns(self):
        ent = props({"asset": "no_such_thing", "pos": [0.0, 0.0]}, {"asset": SHAPE, "pos": [5.0, 5.0]})
        run(ent, slope())
        self.assertEqual(len(ent.lots), 1)
        self.assertTrue(ent.warnings and "no_such_thing" in ent.warnings[0])

    def test_edits_recompute_and_cache(self):
        hm = slope()
        ent = props({"asset": SHAPE, "pos": [0.0, 0.0]})
        run(ent, hm)
        first = ent.lots.lots[0]
        run(ent, hm)
        self.assertIs(ent.lots.lots[0], first)             # cache hit
        ent.set_manual_data({"props": [{"asset": SHAPE, "pos": [30.0, 0.0]}]})
        run(ent, hm)
        np.testing.assert_allclose(ent.lots.lots[0].origin, [30.0, 0.0])

    def test_pads_keep_foliage_off(self):
        from src.core.foliage import keep_out_field
        from src.core.foliage_entity import FoliageEntity
        root = TerrainEntity()
        root.set_property("Size", SIZE)
        ent = props({"asset": "us_barn", "pos": [0.0, 0.0]})
        root.add_child(ent)
        foliage = FoliageEntity()
        root.add_child(foliage)
        root.process(to_device(slope(0.0)), terrain_size=SIZE, input_version="v0")
        field, _sig = keep_out_field(foliage, N)
        self.assertEqual(field[N // 2, N // 2], 1.0)
        ent.set_property("Clear Foliage", False)
        field, _sig = keep_out_field(foliage, N)
        self.assertTrue(field is None or field.max() == 0.0)

    def test_serialization_round_trip(self):
        root = TerrainEntity()
        ent = props({"asset": SHAPE, "pos": [1.0, 2.0], "yaw": 45.0, "scale": 1.5, "z_offset": -0.2})
        root.add_child(ent)
        loaded = SceneSerializer.deserialize_tree(SceneSerializer.serialize_tree(root))
        (child,) = loaded.get_children()
        self.assertEqual(child.entity_type, EntityType.PROPS)
        self.assertEqual(child.manual, ent.manual)


class TestUndo(unittest.TestCase):
    def test_editor_place_move_turn_delete_undo(self):
        from PyQt6.QtGui import QUndoStack
        from src.ui.prop_editor import PropEditController, TOOLS
        stack = QUndoStack()
        ent = PropsEntity()
        ed = PropEditController(stack, lambda: None)
        ed.attach(ent)
        ed.click((5.0, 6.0), 1, 2.0)
        self.assertEqual(ent.manual["props"][0]["asset"], ent.get_property("Asset"))
        self.assertEqual(ed.selected, 0)
        ed.key("Q")
        self.assertEqual(ent.manual["props"][0]["yaw"], 15.0)
        ed.set_tool(TOOLS[1])
        self.assertTrue(ed.begin_drag((5.5, 6.0), 2.0))
        ed.drag((20.0, 21.0))
        ed.end_drag()
        self.assertEqual(ent.manual["props"][0]["pos"], [20.0, 21.0])
        ed.set_selected_value("scale", 2.5)
        self.assertEqual(ent.manual["props"][0]["scale"], 2.5)
        ed.key("Delete")
        self.assertEqual(ent.manual["props"], [])
        for _ in range(4):      # delete, scale, move, turn
            stack.undo()
        self.assertEqual(len(ent.manual["props"]), 1)
        self.assertEqual(ent.manual["props"][0]["pos"], [5.0, 6.0])
        self.assertEqual(ent.manual["props"][0]["yaw"], 0.0)
        stack.undo()
        self.assertEqual(ent.manual["props"], [])


class TestGizmoAndLiveEdits(unittest.TestCase):
    """The translate gizmo, live drags that regenerate nothing, and the pass-through heightmap version."""

    def test_axis_drag_math(self):
        from src.ui import gizmo
        origin = np.array([0.0, 10.0, 0.0])
        # Camera above and south of the origin looking north-down; the ray slides east by 5 m
        eye = np.array([0.0, 60.0, -80.0])
        r0 = origin - eye
        r1 = origin + np.array([5.0, 0.0, 0.0]) - eye
        drag = gizmo.AxisDrag("X", origin, eye, r0)
        self.assertAlmostEqual(drag.offset(eye, r1), 5.0, places=6)
        up = gizmo.AxisDrag("Z", origin, eye, r0)      # Z is up: the ray aimed 3 m higher
        self.assertAlmostEqual(up.offset(eye, origin + np.array([0.0, 3.0, 0.0]) - eye), 3.0, places=6)
        self.assertIsNone(gizmo.closest_param(origin, gizmo.AXES["Y"], eye, gizmo.AXES["Y"]))   # parallel

    def test_pick_and_screen_length(self):
        from src.ui import gizmo

        def project(p):          # a top-down orthographic view: 2 px per metre
            p = np.atleast_2d(p)
            return np.column_stack([100 + 2 * p[:, 0], 100 - 2 * p[:, 2]])
        o = np.zeros(3)
        length = gizmo.screen_length(project, o, px=80)
        self.assertAlmostEqual(length, 40.0)
        self.assertEqual(gizmo.pick((100, 100), project, o, length), "C")
        self.assertEqual(gizmo.pick((150, 101), project, o, length), "X")
        self.assertEqual(gizmo.pick((101, 40), project, o, length), "Y")
        self.assertIsNone(gizmo.pick((160, 160), project, o, length))
        xy, col = gizmo.arrow_triangles(project, o, length, hover="X")
        self.assertEqual(len(xy) % 3, 0)
        self.assertEqual(len(xy), len(col))

    def editor(self, ent, hm):
        from PyQt6.QtGui import QUndoStack
        from src.ui.prop_editor import PropEditController
        from src.core.foliage import bilinear_heights
        live = []
        ed = PropEditController(QUndoStack(), lambda: None, on_live=live.append)
        ed.height_fn = lambda x, z: bilinear_heights(hm, np.column_stack([x, z]), SIZE)
        ed.attach(ent)
        return ed, live

    def test_gizmo_drags_live_then_commit_once(self):
        hm = slope(0.1)
        ent = props({"asset": SHAPE, "pos": [10.0, 20.0]})
        run(ent, hm)
        ed, live = self.editor(ent, hm)
        ed._select(0)
        o = ed.gizmo_origin()
        np.testing.assert_allclose(o, [10.0, ent.lots.lots[0].z, 20.0], atol=1e-6)
        eye = o + np.array([0.0, 50.0, -60.0])
        rev = ent._revision
        self.assertTrue(ed.begin_axis("Y", eye, o - eye))       # Y = north = editor +z
        ed.drag_axis(eye, o + np.array([0.0, 0.0, 7.0]) - eye)
        self.assertEqual(live, [0])
        self.assertEqual(ent._revision, rev, "nothing is committed while dragging")
        self.assertEqual(ed.selected_prop()["pos"], [10.0, 27.0])
        li, lot = ed.live_lot(0)
        np.testing.assert_allclose(lot.origin, [10.0, 27.0])
        self.assertAlmostEqual(lot.z, 10.0 * 0.1 + 50.0, places=3)
        ed.end_drag()
        self.assertEqual(ent.manual["props"][0]["pos"], [10.0, 27.0])
        self.assertEqual(ed.undo_stack.count(), 1)
        # Z: the height offset only
        o = ed.gizmo_origin()
        self.assertTrue(ed.begin_axis("Z", eye, o - eye))
        ed.drag_axis(eye, o + np.array([0.0, 2.0, 0.0]) - eye)
        ed.end_drag()
        self.assertAlmostEqual(ent.manual["props"][0]["z_offset"], 2.0, places=5)
        self.assertEqual(ent.manual["props"][0]["pos"], [10.0, 27.0])
        ed.undo_stack.undo()
        self.assertEqual(ent.manual["props"][0]["z_offset"], 0.0)

    def test_value_drag_is_one_step(self):
        hm = slope(0.0)
        ent = props({"asset": SHAPE, "pos": [0.0, 0.0]})
        run(ent, hm)
        ed, live = self.editor(ent, hm)
        ed._select(0)
        self.assertTrue(ed.begin_value_drag())
        for yaw in (5.0, 10.0, 15.0):
            ed.set_live_value("yaw", yaw)
        self.assertEqual(ent.manual["props"][0]["yaw"], 0.0)
        ed.end_drag()
        self.assertEqual(ent.manual["props"][0]["yaw"], 15.0)
        self.assertEqual(ed.undo_stack.count(), 1)
        self.assertEqual(len(live), 3)

    def test_unlevelled_moves_pass_the_version_through(self):
        hm = slope(0.1)
        root = TerrainEntity()
        ent = props({"asset": SHAPE, "pos": [0.0, 0.0]}, **{"Level Ground": "Off"})
        root.add_child(ent)
        _out, v1 = ent.process(to_device(hm), terrain_size=SIZE, input_version="v0")
        self.assertEqual(v1, "v0")
        ent.set_manual_data({"props": [{"asset": SHAPE, "pos": [30.0, 0.0]}]})
        _out, v2 = ent.process(to_device(hm), terrain_size=SIZE, input_version="v0")
        self.assertEqual(v2, "v0")
        np.testing.assert_allclose(ent.lots.lots[0].origin, [30.0, 0.0])
        # A levelled template changes the heightmap: its own version
        tpl = props({"asset": "us_barn", "pos": [0.0, 0.0]})
        root.add_child(tpl)
        _out, v3 = tpl.process(to_device(slope(0.05)), terrain_size=SIZE, input_version="v0")
        self.assertNotEqual(v3, "v0")

    def test_preview_rows_move_without_rebuild(self):
        from src.preview import scene as ps
        from src.preview.render import Renderer
        from src.exporters.buildings import lot_world
        hm = slope(0.0)
        ent = props({"asset": SHAPE, "pos": [10.0, 20.0]}, {"asset": SHAPE, "pos": [-30.0, 5.0]})
        run(ent, hm)
        sc = ps.build_preview_scene(hm, SIZE, building_entities=[ent])
        self.assertIn((ent.id, 1), sc.lot_rows)
        k, row = sc.lot_rows[(ent.id, 1)][0][:2]
        np.testing.assert_allclose(sc.instances[k].pos[row][:2], [-30.0 + SIZE / 2, 5.0 + SIZE / 2])
        fake = types.SimpleNamespace(_moved_refs=set())
        Renderer._prepare_instances(fake, sc)
        from dataclasses import replace
        moved = replace(ent.lots.lots[1], origin=np.array([50.0, 60.0]))
        pos, R = lot_world(moved, SIZE)
        Renderer.move_lot(fake, sc.lot_rows[(ent.id, 1)], pos, R, 1.0)
        np.testing.assert_allclose(sc.instances[k].pos[row][:2], [50.0 + SIZE / 2, 60.0 + SIZE / 2])
        np.testing.assert_allclose(fake._inst[k][1][row, 9:11], [50.0 + SIZE / 2, 60.0 + SIZE / 2])
        self.assertEqual(fake._moved_refs, {SHAPE})
        # The other prop's row is untouched; the terrain part doesn't depend on unpainted props
        k0, row0 = sc.lot_rows[(ent.id, 0)][0][:2]
        np.testing.assert_allclose(sc.instances[k0].pos[row0][:2], [10.0 + SIZE / 2, 20.0 + SIZE / 2])
        ent.set_manual_data({"props": [{"asset": SHAPE, "pos": [12.0, 20.0]},
                                       {"asset": SHAPE, "pos": [-30.0, 5.0]}]})
        run(ent, hm)
        sc2 = ps.build_preview_scene(hm, SIZE, building_entities=[ent], previous=sc)
        self.assertIs(sc2.terrain, sc.terrain)
        self.assertNotEqual(sc2.keys["buildings"], sc.keys["buildings"])


class TestExport(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.level = os.path.join(self.dir, "lvl")
        os.makedirs(self.level)
        with open(os.path.join(self.level, "info.json"), "w") as f:
            f.write("{}")
        self.hm = slope(0.0)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def items(self):
        with open(os.path.join(self.level, "main", "MissionGroup", "terrano", "items.level.json")) as f:
            return [json.loads(l) for l in f if l.strip()]

    def export(self, ent):
        from src.exporters import beamng
        run(ent, self.hm)
        ok, msg, _f = beamng.export_level(self.level, self.hm, SIZE, [],
                                          beamng.BeamNGExportOptions(resolution=N), building_entities=[ent])
        self.assertTrue(ok, msg)
        return msg

    def test_prefab_with_scale_and_height_offset(self):
        ent = props({"asset": SHAPE, "pos": [10.0, 20.0], "scale": 2.0, "z_offset": 1.0},
                    {"asset": "us_barn", "pos": [-80.0, -80.0]}, **{"Pad Material": "Dirt"})
        self.export(ent)
        prefabs = [o for o in self.export_items_named("prop_")]
        self.assertEqual(len(prefabs), 2)
        sign = next(p for p in prefabs if "sign" in p["filename"])
        self.assertEqual(sign["scale"], [2.0, 2.0, 2.0])
        np.testing.assert_allclose(sign["position"], [10.0 + SIZE / 2, 20.0 + SIZE / 2, 51.0], atol=1e-3)
        with open(os.path.join(self.level, "terrano.terrain.json")) as f:
            meta = json.load(f)
        self.assertIn("Dirt", meta["materials"])

    def export_items_named(self, prefix):
        return [o for o in self.items() if o["class"] == "Prefab" and o.get("name", "").startswith(prefix)]

    def test_expanded_objects_scale_about_the_origin(self):
        ent = props({"asset": "us_barn", "pos": [0.0, 0.0], "scale": 0.5}, **{"Expand Prefabs": True,
                                                                              "Level Ground": "Off"})
        self.export(ent)
        from src.settlements.lots import resolve_lot
        t = resolve_lot("us_barn")
        statics = [o for o in self.items() if o["class"] == "TSStatic"]
        self.assertEqual(len(statics), len(t.objects))
        for o in statics:
            self.assertAlmostEqual(o["scale"][0], 0.5 * next(
                ob.scale for ob in t.objects if ob.ref == o["shapeName"]), places=4)
        far = max(np.hypot(*ob.pos[:2]) for ob in t.objects)
        got = max(np.hypot(o["position"][0] - SIZE / 2, o["position"][1] - SIZE / 2) for o in statics)
        self.assertAlmostEqual(got, 0.5 * far, places=2)

    def test_preview_instances(self):
        from src.exporters.buildings import preview_instances
        ent = props({"asset": SHAPE, "pos": [10.0, 20.0], "z_offset": 2.0})
        run(ent, self.hm)
        statics, _forest = preview_instances([ent], SIZE)
        (rows,) = statics.values()
        np.testing.assert_allclose(rows[0][0], [10.0 + SIZE / 2, 20.0 + SIZE / 2, 52.0], atol=1e-3)


if __name__ == "__main__":
    unittest.main()
