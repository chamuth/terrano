import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

import numpy as np

from src.core.backend import xp, to_cpu
from src.core.scene import Entity, EntityType, TerrainEntity
from src.core.water import River
from src.core.water_entity import WaterEntity
from src.core.foliage_entity import FoliageEntity
from src.core.settlement import Settlement
from src.core.serializer import SceneSerializer
from src.core.ambience import (ZONE_CLASSES, REGION_PRESETS, SFX_AMBIENCES, WIND_BIOMES, ZoneParams,
                               classify_zones, merge_rectangles, river_ribbons, shore_points)
from src.core.ambience_entity import AmbienceEntity
from src.exporters import beamng
from src.exporters.ambience import AUDIO_DIR, AUDIO_BACKUP, FOREST_FILE, RIBBON_FILE
from tests.test_water import FixedTerrain, valley, bowl, SIZE, N


class Town(Entity):
    """Settlement stand-in: a pass-through node holding one town."""

    def __init__(self, center=(0.0, 0.0), radius=300.0):
        super().__init__("Town", entity_type=EntityType.SETTLEMENT)
        self.define_property("Tree Density %", float, 30.0, 0.0, 100.0)
        self.signature = "town"
        self.settlements = [Settlement(id="t1", kind="Town", center=center, radius=radius, cls="A")]


def scene(hm, *extra, water=True, foliage=True):
    root = TerrainEntity()
    root.set_property("Size", SIZE)
    root.add_child(FixedTerrain(hm))
    nodes = {}
    if water:
        nodes["water"] = WaterEntity()
        nodes["water"].set_property("Min Catchment (km2)", 0.2)
        root.add_child(nodes["water"])
    for e in extra:
        root.add_child(e)
    if foliage:
        nodes["foliage"] = FoliageEntity()
        root.add_child(nodes["foliage"])
    nodes["ambience"] = AmbienceEntity()
    root.add_child(nodes["ambience"])
    return root, nodes


def run(root):
    hm, _ = root.process(xp.zeros((N, N), xp.float32), terrain_size=SIZE, input_version="ROOT")
    return np.array(to_cpu(hm))


def zone_at(zones, x, z):
    for cls, x0, z0, x1, z1 in zones:
        if x0 <= x < x1 and z0 <= z < z1:
            return cls
    return None


class TestZones(unittest.TestCase):
    def test_rectangles_cover_labels_disjointly(self):
        rng = np.random.RandomState(3)
        labels = rng.randint(-1, 3, (12, 12))
        labels[3:9, 2:10] = 1
        cover = np.full(labels.shape, -2)
        rects = merge_rectangles(labels)
        for lab, r0, c0, r1, c1 in rects:
            self.assertTrue((cover[r0:r1, c0:c1] == -2).all(), "rectangles never overlap")
            self.assertTrue((labels[r0:r1, c0:c1] == lab).all())
            cover[r0:r1, c0:c1] = lab
        np.testing.assert_array_equal(cover[labels >= 0], labels[labels >= 0])
        self.assertTrue((cover[labels < 0] == -2).all())
        self.assertLess(len(rects), (labels >= 0).sum() / 2, "same-label blocks merge")

    def test_classes(self):
        n = 128
        x = np.linspace(-SIZE / 2, SIZE / 2, n)
        X, Z = np.meshgrid(x, x)
        hm = (np.clip(X, 0, None) * 0.4).astype(np.float32)          # flat west, a ramp to a ridge east
        forest = ((Z < -300) & (X < 0)).astype(np.float32)
        town = (np.hypot(X + 500, Z - 500) < 250).astype(np.float32)
        coast = np.hypot(X + 900, Z).astype(np.float32) - 50          # metres from a lake in the west
        zones = classify_zones(hm, SIZE, ZoneParams(cell=100.0), forest=forest, town=town, coast_dist=coast)
        self.assertEqual(zone_at(zones, -400, -700), "Forest")
        self.assertEqual(zone_at(zones, -500, 500), "Town")
        self.assertEqual(zone_at(zones, -900, 0), "Coast")
        self.assertEqual(zone_at(zones, -300, 150), "Field")
        self.assertEqual(zone_at(zones, 900, 0), "Mountain")
        self.assertEqual(zone_at(zones, 400, 0), "Hill")
        area = sum((x1 - x0) * (z1 - z0) for _c, x0, z0, x1, z1 in zones)
        self.assertAlmostEqual(area, SIZE * SIZE, delta=1.0, msg="the zones tile the whole map")
        # A mask keeps zones out of its outside
        mask = (X < 0).astype(np.float32)
        zones = classify_zones(hm, SIZE, ZoneParams(cell=100.0), mask=mask)
        self.assertIsNone(zone_at(zones, 600, 0))
        self.assertIsNotNone(zone_at(zones, -600, 0))

    def test_presets_name_real_datablocks(self):
        for region, preset in REGION_PRESETS.items():
            for cls in ZONE_CLASSES:
                self.assertIn(preset[f"{cls} Ambience"], SFX_AMBIENCES, region)
            self.assertIn(preset["Wind Biome"], WIND_BIOMES)


class TestRibbonsAndShores(unittest.TestCase):
    def test_ribbons_pair_banks(self):
        s = np.linspace(0, 600, 61)
        pts = np.column_stack([s, 50 * np.sin(s / 150)])
        surface = np.where(s < 300, 100 - 0.01 * s, 97 - 0.2 * (s - 300))      # calm, then a 20% fall
        r = River(points=pts, surface=surface, width=np.full(len(s), 12.0), depth=np.full(len(s), 1.5))
        rbs = river_ribbons([r], spacing=20.0, waterfall_slope=8.0)
        self.assertEqual([rb.waterfall for rb in rbs], [False, True])
        for rb in rbs:
            self.assertGreaterEqual(len(rb.left), 2)
            np.testing.assert_allclose(rb.widths(), 12.0, atol=0.5)
            self.assertTrue(np.all(np.diff(rb.z) <= 1e-4))
        self.assertGreater(rbs[1].speed, rbs[0].speed)
        np.testing.assert_allclose(rbs[0].centre()[-1], rbs[1].centre()[0], atol=1e-3, err_msg="pieces meet")

    def test_shore_points(self):
        n = 200
        x = np.linspace(-SIZE / 2, SIZE / 2, n)
        X, Z = np.meshgrid(x, x)
        lake = np.hypot(X, Z) < 300
        level = np.where(lake, 42.0, np.nan)
        pts = shore_points(lake, level, SIZE, spacing=100.0)
        self.assertGreater(len(pts), 10)
        r = np.hypot(pts[:, 0], pts[:, 2])
        self.assertTrue(np.all(np.abs(r - 300) < 2 * SIZE / (n - 1)), "on the shore")
        np.testing.assert_allclose(pts[:, 1], 42.0)
        d = np.hypot(pts[:, None, 0] - pts[None, :, 0], pts[:, None, 2] - pts[None, :, 2])
        self.assertGreaterEqual(d[~np.eye(len(pts), dtype=bool)].min(), 100.0)


class TestAmbienceNode(unittest.TestCase):
    def test_scene_and_cache(self):
        import src.core.ambience_entity as module
        root, nodes = scene(valley(), Town((0.0, 700.0), 250.0))
        amb = nodes["ambience"]
        with mock.patch.object(module, "classify_zones", wraps=module.classify_zones) as cz:
            hm = run(root)
            run(root)
            self.assertEqual(cz.call_count, 1, "cached")
            amb.set_property("Field Ambience", "Amb_WC_Field")      # export-only: no re-placement
            run(root)
            self.assertEqual(cz.call_count, 1)
            nodes["foliage"].set_property("Seed", 9)                 # foliage doesn't change the version
            run(root)
            self.assertEqual(cz.call_count, 2)
        out = run(root)
        np.testing.assert_array_equal(out, hm)
        s = amb.ambience
        classes = {z[0] for z in s.zones}
        self.assertIn("Town", classes)
        self.assertTrue(classes & {"Forest", "Forest River"})
        self.assertEqual(zone_at(s.zones, 0.0, 700.0), "Town")
        self.assertGreater(len(s.ribbons), 0)
        self.assertIsNotNone(s.forest_grid)
        self.assertGreater(s.forest_grid.sum(), 0)

    def test_lake_shores(self):
        root, nodes = scene(bowl(), foliage=False)
        run(root)
        s = nodes["ambience"].ambience
        self.assertGreater(len(s.shores), 0)
        self.assertIn("Coast", {z[0] for z in s.zones})

    def test_region_preset_and_serialization(self):
        amb = AmbienceEntity()
        amb.set_property("Forest Ambience", "Amb_WC_City")          # a user edit stays
        amb.set_property("Region", "Italy")
        self.assertEqual(amb.get_property("Field Ambience"), "Amb_IT_Field_01")
        self.assertEqual(amb.get_property("Forest Ambience"), "Amb_WC_City")
        self.assertEqual(amb.get_property("Reverb"), "Reverb_IT_Open")
        root = TerrainEntity()
        root.add_child(amb)
        data = json.loads(json.dumps(SceneSerializer.serialize_tree(root)))
        copy = SceneSerializer.deserialize_tree(data).get_children()[0]
        self.assertIsInstance(copy, AmbienceEntity)
        self.assertEqual(copy.get_property("Region"), "Italy")
        self.assertEqual(copy.get_property("Forest Ambience"), "Amb_WC_City")
        self.assertEqual(copy.get_property("Field Ambience"), "Amb_IT_Field_01")


class TestAmbienceExport(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.level = os.path.join(self.dir, "lvl")
        os.makedirs(os.path.join(self.level, "main", "MissionGroup"))
        os.makedirs(os.path.join(self.level, AUDIO_DIR))
        with open(os.path.join(self.level, "info.json"), "w") as f:
            f.write("{}")
        with open(os.path.join(self.level, AUDIO_DIR, RIBBON_FILE), "w") as f:
            f.write('{"name":"old river"}\n')

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_export(self):
        root, nodes = scene(valley(), Town((0.0, 700.0), 250.0))
        hm = run(root)
        foliage, amb = nodes["foliage"], nodes["ambience"]
        # Item shapes come from the level's datablocks (no catalog here)
        types = set()
        for tp in foliage.tier_params().values():
            types |= set(tp.types()) | set(tp.boulder_type_list())
        os.makedirs(os.path.join(self.level, "art", "forest"))
        with open(os.path.join(self.level, "art", "forest", "managedItemData.json"), "w") as f:
            json.dump({t: {"class": "TSForestItemData", "shapeFile": f"/art/shapes/trees/{t}.dae"} for t in types}, f)
        opts = beamng.BeamNGExportOptions(resolution=N)
        for _ in range(2):  # re-export is idempotent
            ok, msg, _files = beamng.export_level(self.level, hm, SIZE, [], opts, foliage_entities=[foliage],
                                                  ambience_entities=[amb])
            self.assertTrue(ok, msg)
        self.assertIn("sound zones", msg)
        with open(os.path.join(self.level, "main", "MissionGroup", "terrano", "items.level.json")) as f:
            items = [json.loads(l) for l in f if l.strip()]
        spaces = [o for o in items if o["class"] == "SFXSpace"]
        self.assertEqual(len(spaces), len([z for z in amb.ambience.zones if amb.zone_ambience(z[0])]))
        for o in spaces:
            self.assertIn(o["soundAmbience"], SFX_AMBIENCES)
            self.assertTrue(0 <= o["position"][0] <= SIZE and 0 <= o["position"][1] <= SIZE)
            self.assertGreater(o["scale"][2], 1000.0)
        area = sum(o["scale"][0] * o["scale"][1] for o in spaces)
        self.assertAlmostEqual(area, SIZE * SIZE, delta=1.0)
        town = [o for o in spaces if o["soundAmbience"] == amb.zone_ambience("Town")]
        self.assertTrue(any(abs(o["position"][0] - SIZE / 2) <= o["scale"][0] / 2 and
                            abs(o["position"][1] - (700 + SIZE / 2)) <= o["scale"][1] / 2 for o in town))
        reverb = [o for o in items if o["class"] == "SFXEmitter" and o["name"] == "amb_reverb"]
        self.assertEqual(len(reverb), 1)
        self.assertEqual(reverb[0]["track"], "snapshot:>Reverb_EC")
        self.assertFalse(reverb[0]["is3D"])
        # Forest wind file in the game's format
        with open(os.path.join(self.level, AUDIO_DIR, FOREST_FILE)) as f:
            rows = [json.loads(l) for l in f if l.strip()]
        self.assertEqual(rows[0]["type"], "meta")
        self.assertEqual(rows[0]["mainEvent"], WIND_BIOMES["Coniferous / Deciduous 1"][0])
        self.assertEqual(rows[0]["roomtoneEnabled"], 1)
        shapes = {r["shape"]: r for r in rows[1:]}
        canopy = foliage.tier_params()["Canopy"].types()
        self.assertEqual(shapes[f"/art/shapes/trees/{canopy[0]}.dae"]["classSel"], 3)
        rocks = set(foliage.tier_params()["Rocks"].types()) - set(canopy)
        for t in rocks:
            self.assertEqual(shapes[f"/art/shapes/trees/{t}.dae"]["include"], 0, "rocks make no wind sound")
        # Ribbons replace the level's own (kept in the backup)
        with open(os.path.join(self.level, AUDIO_DIR, RIBBON_FILE)) as f:
            ribbons = [json.loads(l) for l in f if l.strip()]
        self.assertEqual(len(ribbons), len(amb.ambience.ribbons))
        rb = ribbons[0]
        self.assertEqual(len(rb["nodes"]) % 2, 0)
        self.assertGreaterEqual(len(rb["nodes"]), 4)
        a, b = rb["nodes"][0], rb["nodes"][1]
        width = np.hypot(a["x"] - b["x"], a["y"] - b["y"])
        np.testing.assert_allclose(width, amb.ambience.ribbons[0].widths()[0], atol=0.01)
        with open(os.path.join(self.level, AUDIO_BACKUP, RIBBON_FILE)) as f:
            self.assertIn("old river", f.read())
        # Without rivers the level's own ribbons come back
        amb.set_property("Rivers Enabled", False)
        run(root)
        beamng.export_level(self.level, hm, SIZE, [], opts, foliage_entities=[foliage], ambience_entities=[amb])
        with open(os.path.join(self.level, AUDIO_DIR, RIBBON_FILE)) as f:
            self.assertIn("old river", f.read())

    def test_shore_emitters(self):
        root, nodes = scene(bowl(), foliage=False)
        hm = run(root)
        amb = nodes["ambience"]
        ok, msg, _ = beamng.export_level(self.level, hm, SIZE, [], beamng.BeamNGExportOptions(resolution=N),
                                         ambience_entities=[amb])
        self.assertTrue(ok, msg)
        with open(os.path.join(self.level, "main", "MissionGroup", "terrano", "items.level.json")) as f:
            items = [json.loads(l) for l in f if l.strip()]
        shores = [o for o in items if o["class"] == "SFXEmitter" and o["name"].startswith("amb_shore")]
        self.assertEqual(len(shores), len(amb.ambience.shores))
        self.assertTrue(all(o["track"] == amb.get_property("Shore Event") for o in shores))
        self.assertTrue(all(o["useTrackDescriptionOnly"] for o in shores))


class TestMixer(unittest.TestCase):
    def node(self):
        from src.core.ambience import AmbienceSet, Ribbon
        amb = AmbienceEntity()
        s = AmbienceSet(size=1000.0)
        s.zones = [("Forest", -500, -500, 0, 500), ("Field", 0, -500, 500, 500)]
        x = np.linspace(-400, 400, 9, dtype=np.float32)
        s.ribbons = [Ribbon(left=np.column_stack([x, np.full(9, 205.0)]).astype(np.float32),
                            right=np.column_stack([x, np.full(9, 195.0)]).astype(np.float32),
                            z=np.full(9, 10.0, np.float32), depth=np.ones(9, np.float32))]
        grid = np.zeros((63, 63), np.float32)
        grid[:, :31] = 3.0                                     # trees in the western half
        s.forest_grid = grid
        s.shores = np.array([[300.0, 10.0, -300.0]], np.float32)
        amb.ambience = s
        return amb

    def gains(self, mixer, x, y, z=12.0):
        """Voices at editor-world x/z (the mixer works in BeamNG's frame)."""
        return {v.key.split(":")[0] + ":" + v.sample.rsplit("/", 1)[-1]: v for v in mixer.voices((x + 500, y + 500, z))}

    def test_voices(self):
        from src.preview.ambience_mix import AmbienceMixer
        amb = self.node()
        mixer = AmbienceMixer([amb], 1000.0, height_fn=lambda x, y: 10.0)
        forest_bed = "bed:" + amb.preview_sound("Forest").rsplit("/", 1)[-1]
        field_bed = "bed:" + amb.preview_sound("Field").rsplit("/", 1)[-1]
        deep_forest = self.gains(mixer, -300, -300)
        self.assertGreater(deep_forest[forest_bed].gain, 0.4)
        self.assertNotIn(field_bed, deep_forest)
        edge = self.gains(mixer, 0, -300)
        self.assertAlmostEqual(edge[forest_bed].gain, edge[field_bed].gain, places=5, msg="crossfade at the border")
        wind = [v for v in mixer.voices((200, 200, 12)) if v.key.startswith("wind")][0]
        self.assertGreater(wind.gain, 0.3)
        self.assertLess(wind.pos[0], 500, "the wind comes from the forest")
        field = [v for v in mixer.voices((900, 200, 12)) if v.key.startswith("wind")][0]
        self.assertEqual(field.gain, 0.0)
        # River: loud near, closest point on the ribbon, silent far away
        near = [v for v in mixer.voices((600, 720, 12)) if v.key.startswith("river")][0]
        np.testing.assert_allclose(near.pos[:2], (600, 700), atol=1e-6)
        far = [v for v in mixer.voices((600, 100, 12)) if v.key.startswith("river")][0]
        self.assertGreater(near.gain, 0.3)
        self.assertLess(far.gain, near.gain)
        # Shore within its max distance only
        shore_near = [v for v in mixer.voices((820, 200, 12)) if v.key.startswith("shore")][0]
        shore_far = [v for v in mixer.voices((100, 900, 12)) if v.key.startswith("shore")][0]
        self.assertGreater(shore_near.gain, 0.3)
        self.assertEqual(shore_far.gain, 0.0)
        # High above the ground the beds fade
        high = self.gains(mixer, -300, -300, z=900.0)
        self.assertLess(high[forest_bed].gain, deep_forest[forest_bed].gain * 0.5)


class TestSoundButton(unittest.TestCase):
    """In its own module like test_level_media: an EditorWindow among test_ui's widgets crashes at exit."""

    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_sound_button_in_editor(self):
        from src.ui.editor_window import EditorWindow
        ed = EditorWindow()
        try:
            self.assertIn(ed.sound_btn, ed.real_controls)
            ed.sound_btn.setChecked(True)            # with or without an audio device: never raises
            ed._set_sound_volume(30.0)
            if ed.sound_btn.isChecked():
                self.assertAlmostEqual(ed.ambience_player.volume, 0.3)
                ed.ambience_player._tick()           # not in the Real view: paused, nothing created
                self.assertFalse(ed.ambience_player._sounds)
            ed.sound_btn.setChecked(False)
        finally:
            ed.settings.remove("real/volume")
            ed.close()
            ed.deleteLater()


if __name__ == "__main__":
    unittest.main()
