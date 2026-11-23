
import unittest
from src.core.scene import GeneratorEntity, FilterEntity

class TestDynamicNaming(unittest.TestCase):
    def test_generator_naming(self):
        # 1. Default creation
        gen = GeneratorEntity("Generator")
        self.assertEqual(gen.name, "Perlin Noise")
        self.assertFalse(gen._has_custom_name)
        
        # 2. Change Type -> Name should change
        gen.set_property("Type", "Voronoi")
        self.assertEqual(gen.name, "Voronoi")
        self.assertFalse(gen._has_custom_name)
        
        # 3. Rename manually
        gen.name = "My Custom Generator"
        self.assertTrue(gen._has_custom_name)
        
        # 4. Change Type -> Name should NOT change
        gen.set_property("Type", "Simplex Noise")
        self.assertEqual(gen.name, "My Custom Generator")
        
    def test_filter_naming(self):
        # 1. Default creation
        filt = FilterEntity("Filter")
        self.assertEqual(filt.name, "Erosion")
        self.assertFalse(filt._has_custom_name)
        
        # 2. Change Type -> Name should change
        filt.set_property("Type", "River")
        self.assertEqual(filt.name, "River")
        self.assertFalse(filt._has_custom_name)
        
        # 3. Rename manually
        filt.name = "My Custom Filter"
        self.assertTrue(filt._has_custom_name)
        
        # 4. Change Type -> Name should NOT change
        filt.set_property("Type", "Terrace")
        self.assertEqual(filt.name, "My Custom Filter")

    def test_initial_custom_name(self):
        # If created with a custom name, it should respect it
        gen = GeneratorEntity("Specific Noise")
        self.assertEqual(gen.name, "Specific Noise")
        # Note: In current impl, __init__ only checks for "Generator" or "New Generator"
        # So passing "Specific Noise" implies it WAS customized at creation? 
        # Actually, __init__ logic: if name in [...]: set_name_auto...
        # So if name is "Specific Noise", it WON'T call set_name_auto.
        # But _has_custom_name starts as False.
        # So let's check if changing type updates it.
        # Ideally, if I load a saved project, I want names to persist.
        # Loading usually sets properties.
        # If I init with "Specific Noise", _has_custom_name is False.
        # So changing property WOULD change name. 
        # This might be desired behavior for new entities, but maybe not unique ones?
        # But usually unique names come from user renaming.
        # If I pass a name to __init__, is it a custom name?
        # In this context, yes.
        
        # Let's see behavior:
        gen.set_property("Type", "Voronoi")
        self.assertEqual(gen.name, "Voronoi") # This updates because _has_custom_name is False
        
        # If we want __init__ with specific name to be treated as custom, we'd need to set flag.
        # But for now, let's just verify consistent behavior with implementation.

if __name__ == '__main__':
    unittest.main()


class TestNamesSurviveSaving(unittest.TestCase):
    def test_round_trip_keeps_custom_and_automatic_names(self):
        from src.core.scene import TerrainEntity
        from src.core.serializer import SceneSerializer
        root = TerrainEntity()
        hills = GeneratorEntity("Generator")
        hills.set_property("Type", "Voronoi")
        hills.name = "Hills"
        auto = GeneratorEntity("Generator")
        auto.set_property("Type", "Simplex Noise")
        root.add_child(hills)
        root.add_child(auto)
        data = SceneSerializer.serialize_tree(root)
        loaded = SceneSerializer.deserialize_tree(data)
        a, b = loaded.get_children()
        self.assertEqual((a.name, a._has_custom_name), ("Hills", True))
        self.assertEqual((b.name, b._has_custom_name), ("Simplex Noise", False))
        b.set_property("Type", "Voronoi")
        self.assertEqual(b.name, "Voronoi", "automatic names keep following the type")
        # Older files without the flag: a name other than the automatic one is the user's
        for d in data["children"]:
            d.pop("custom_name")
        a, b = SceneSerializer.deserialize_tree(data).get_children()
        self.assertEqual((a.name, a._has_custom_name, b._has_custom_name), ("Hills", True, False))
