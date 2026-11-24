import json
from src.core.scene import Entity, TerrainEntity, GeneratorEntity, FilterEntity, MaskEntity, EntityType

class SceneSerializer:
    @staticmethod
    def serialize_entity(entity):
        """Recursively serialize an entity into a dictionary."""
        data = {
            "id": entity.id,
            "type": entity.entity_type.name, # Use Enum name string e.g. "ROOT", "GENERATOR"
            "name": entity.name,
            "custom_name": bool(entity._has_custom_name),
            "properties": {},
            "children": []
        }
        
        # Serialize Properties (Value only, schema is hardcoded in class def)
        # We only save values to keep JSON clean.
        # But wait, if schema changes in potential updates, loading might be tricky?
        # Standard approach: Save values. Class __init__ defines schema.
        # We assume backward compatibility handling will be in deserialize/class code.
        for prop_name, prop_data in entity.properties.items():
            data["properties"][prop_name] = prop_data["value"]

        # Non-property state (e.g. hand-placed road control points)
        extra = entity.get_extra_data()
        if extra is not None:
            data["data"] = extra
            
        # Recurse
        for child in entity.get_children():
            data["children"].append(SceneSerializer.serialize_entity(child))
            
        return data

    @staticmethod
    def serialize_tree(root_entity):
        """Serialize the entire tree starting from root."""
        return SceneSerializer.serialize_entity(root_entity)

    @staticmethod
    def deserialize_tree(data):
        """Reconstruct the entity tree from dictionary."""
        # 1. Create Root (or current node)
        type_str = data.get("type", "ROOT")
        name = data.get("name", "Entity")
        
        entity = None
        
        # Factory
        if type_str == "ROOT":
            entity = TerrainEntity() # Handles defaults
        elif type_str == "GENERATOR":
            entity = GeneratorEntity(name)
        elif type_str == "FILTER":
            entity = FilterEntity(name)
        elif type_str == "MASK":
            entity = MaskEntity(name)
        elif type_str == "ROAD":
            from src.core.road_entity import RoadNetworkEntity
            entity = RoadNetworkEntity(name)
        elif type_str == "FOLIAGE":
            from src.core.foliage_entity import FoliageEntity
            entity = FoliageEntity(name)
        elif type_str == "GROUND_COVER":
            from src.core.ground_cover_entity import GroundCoverEntity
            entity = GroundCoverEntity(name)
        elif type_str == "WATER":
            from src.core.water_entity import WaterEntity
            entity = WaterEntity(name)
        elif type_str == "ROADSIDE":
            from src.core.roadside_entity import RoadsideEntity
            entity = RoadsideEntity(name)
        elif type_str == "SETTLEMENT":
            from src.core.settlement_entity import SettlementEntity
            entity = SettlementEntity(name)
        elif type_str == "BUILDINGS":
            from src.core.buildings_entity import BuildingsEntity
            entity = BuildingsEntity(name)
        elif type_str == "PROPS":
            from src.core.props_entity import PropsEntity
            entity = PropsEntity(name)
        elif type_str == "AMBIENCE":
            from src.core.ambience_entity import AmbienceEntity
            entity = AmbienceEntity(name)
        else:
            # Fallback or error
            print(f"Unknown entity type: {type_str}")
            return None
            
        # 2. Restore ID
        if "id" in data:
            entity.id = data["id"]
            
        # 3. Restore Properties (dynamic ones, e.g. Ground Cover layers, are defined first)
        props = data.get("properties", {})
        entity.prepare_load(props, data.get("data"))
        for key, value in props.items():
            # We use set_property to ensure checks/signals (though signals might not be bound yet)
            # Safe set: only if property exists
            if key in entity.properties:
                entity.set_property(key, value)

        # Restoring "Type" auto-names the node: put the saved name back. Files without the flag treat a
        # name other than the automatic one as the user's.
        auto = entity.name
        if type_str != "ROOT":
            entity._name = name
            entity._has_custom_name = bool(data.get("custom_name", name != auto))

        if "data" in data:
            entity.set_extra_data(data["data"])

        # 4. Restore Children
        children_data = data.get("children", [])
        for child_data in children_data:
            child_ent = SceneSerializer.deserialize_tree(child_data)
            if child_ent:
                entity.add_child(child_ent)
                
        return entity

    @staticmethod
    def clone_entity(entity):
        """
        A deep copy of an entity and its children with new ids (for duplicate and paste).
        Names keep their custom/automatic state; painted mask bitmaps (kept in memory, saved
        through save_data) are copied too.
        """
        data = SceneSerializer.serialize_entity(entity)
        return SceneSerializer.entity_from_data(data, source=entity)

    @staticmethod
    def entity_from_data(data, source=None):
        """Build an entity tree from serialize_entity() data with new ids (clipboard paste)."""
        import copy

        def strip(d):
            d = dict(d)
            d.pop("id", None)
            d["children"] = [strip(c) for c in d.get("children", [])]
            return d

        clone = SceneSerializer.deserialize_tree(strip(data))
        if clone is None:
            return None

        def fix(new, old_data, old):
            new._name = old_data.get("name", new._name)
            new._has_custom_name = bool(old_data.get("custom_name", getattr(old, "_has_custom_name", True)))
            if old is not None and getattr(old, "mask_data", None) is not None:
                new.mask_data = old.mask_data.copy()
                if hasattr(new, "invalidate"):
                    new.invalidate()
            old_children = old.get_children() if old is not None else []
            for i, (nc, cd) in enumerate(zip(new.get_children(), old_data.get("children", []))):
                fix(nc, cd, old_children[i] if i < len(old_children) else None)

        fix(clone, data, source)
        return clone

