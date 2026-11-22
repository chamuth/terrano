from PyQt6.QtGui import QUndoCommand
from src.core.scene import Entity

class AddEntityCommand(QUndoCommand):
    def __init__(self, parent, entity, row=None):
        super().__init__(f"Add {entity.name}")
        self.parent = parent
        self.entity = entity
        self.row = row
        
    def redo(self):
        if self.row is not None:
            self.parent.add_child(self.entity, self.row)
        else:
            self.parent.add_child(self.entity)
        # Signal is emitted by Entity.add_child
        
    def undo(self):
        self.entity.set_parent(None)
        # Signal is emitted by Entity.set_parent

class RemoveEntityCommand(QUndoCommand):
    def __init__(self, entity):
        super().__init__(f"Delete {entity.name}")
        self.entity = entity
        self.parent = entity._parent
        self.row = -1
        if self.parent:
            try:
                self.row = self.parent._children.index(entity)
            except ValueError:
                self.row = -1

    def redo(self):
        if self.entity._parent:
            self.entity.set_parent(None)
            
    def undo(self):
        if self.parent and self.row != -1:
            self.parent.add_child(self.entity, self.row)

class RenameEntityCommand(QUndoCommand):
    def __init__(self, entity, new_name):
        super().__init__(f"Rename to {new_name}")
        self.entity = entity
        self.old_name = entity.name
        self.new_name = new_name
        
    def redo(self):
        self.entity.name = self.new_name
        
    def undo(self):
        self.entity.name = self.old_name

class PropertyChangeCommand(QUndoCommand):
    """
    One property edit. Consecutive edits of the same property of the same entity within
    MERGE_SECONDS merge into one undo step (a slider drag or typing a number is one step);
    undo then restores the value from before the first of them.
    """
    MERGE_ID = 1001
    MERGE_SECONDS = 1.5

    def __init__(self, entity, prop_name, new_value, merge=True, group=None):
        super().__init__(f"Change {prop_name}")
        import time
        self.entity = entity
        self.prop_name = prop_name
        self.new_value = new_value
        self.old_value = entity.get_property(prop_name)
        self.merge = merge
        self.group = group        # edits of one drag share a token: they merge however long the drag takes
        self.time = time.monotonic()

    def redo(self):
        self.entity.set_property(self.prop_name, self.new_value)

    def undo(self):
        self.entity.set_property(self.prop_name, self.old_value)

    def id(self):
        return self.MERGE_ID if self.merge else -1

    def mergeWith(self, other):
        if not (isinstance(other, PropertyChangeCommand) and other.merge and other.entity is self.entity
                and other.prop_name == self.prop_name):
            return False
        same_drag = self.group is not None and other.group is self.group
        if not same_drag and (other.group is not None and self.group is not None
                              or other.time - self.time > self.MERGE_SECONDS):
            return False
        self.new_value = other.new_value
        self.time = other.time
        return True


class PropertiesChangeCommand(QUndoCommand):
    """Several properties of one entity set together (a Min .. Max range). Merges like PropertyChangeCommand."""
    MERGE_ID = 1002
    MERGE_SECONDS = PropertyChangeCommand.MERGE_SECONDS

    def __init__(self, entity, values, merge=True, group=None, label=None):
        super().__init__(f"Change {label or ', '.join(values)}")
        import time
        self.entity = entity
        self.new_values = dict(values)
        self.old_values = {k: entity.get_property(k) for k in values}
        self.merge = merge
        self.group = group
        self.time = time.monotonic()

    def redo(self):
        for k, v in self.new_values.items():
            self.entity.set_property(k, v)

    def undo(self):
        for k, v in self.old_values.items():
            self.entity.set_property(k, v)

    def id(self):
        return self.MERGE_ID if self.merge else -1

    def mergeWith(self, other):
        if not (isinstance(other, PropertiesChangeCommand) and other.merge and other.entity is self.entity
                and set(other.new_values) == set(self.new_values)):
            return False
        same_drag = self.group is not None and other.group is self.group
        if not same_drag and (other.group is not None and self.group is not None
                              or other.time - self.time > self.MERGE_SECONDS):
            return False
        self.new_values = dict(other.new_values)
        self.time = other.time
        return True

class MoveEntityCommand(QUndoCommand):
    def __init__(self, entity, new_parent, new_index):
        super().__init__(f"Move {entity.name}")
        self.entity = entity
        self.new_parent = new_parent
        self.new_index = new_index
        
        self.old_parent = entity._parent
        self.old_index = -1
        if self.old_parent:
            try:
                self.old_index = self.old_parent._children.index(entity)
            except ValueError:
                self.old_index = -1
                
    def redo(self):
        # Remove from old parent first
        current_parent = self.entity._parent
        if current_parent:
            current_parent.remove_child(self.entity)
        
        # Add to new parent at index
        if self.new_parent:
             self.new_parent.add_child(self.entity, self.new_index)
             
    def undo(self):
        # Remove from new parent
        if self.new_parent:
            self.new_parent.remove_child(self.entity)
            
        # Add back to old parent
        if self.old_parent:
            self.old_parent.add_child(self.entity, self.old_index)

class ApplyPresetCommand(QUndoCommand):
    """
    Sets a preset's property values. `data`: the preset's extra data; for nodes with dynamic
    properties (Ground Cover layers: `layers_snapshot`/`prepare_load`) the preset's layers replace
    the node's, and undo restores them.
    """

    def __init__(self, entity, preset_name, new_properties, data=None):
        super().__init__(f"Apply Preset {preset_name}")
        self.entity = entity
        self.new_properties = new_properties
        self.data = data
        self.structural = hasattr(entity, "layers_snapshot")
        self.old_layers = entity.layers_snapshot() if self.structural else None
        self.old_properties = {key: entity.get_property(key) for key in new_properties
                               if key in entity.properties}

    def redo(self):
        if self.structural:
            self.entity.prepare_load(self.new_properties, self.data)
        for key, value in self.new_properties.items():
            self.entity.set_property(key, value)
        if self.structural:
            self.entity.invalidate()

    def undo(self):
        if self.structural:
            self.entity.restore_layers(self.old_layers, notify=False)
        for key, value in self.old_properties.items():
            self.entity.set_property(key, value)
        if self.structural:
            self.entity.invalidate()


class EditGroundLayersCommand(QUndoCommand):
    """Structural edit of a Ground Cover node's layer list (add / remove / move / rename / duplicate):
    snapshots before and after (layers_snapshot), so undo restores the removed layers' settings too."""

    def __init__(self, entity, old, new, label="Edit Layers", affects_output=True):
        super().__init__(label)
        self.entity = entity
        self.old = old
        self.new = new
        self.affects_output = affects_output     # False for renames: nothing is repainted

    def _apply(self, snap):
        if self.affects_output:
            self.entity.restore_layers(snap)
        else:
            self.entity.restore_layers(snap, notify=False)
            self.entity.changed.emit()

    def redo(self):
        self._apply(self.new)

    def undo(self):
        self._apply(self.old)


class EditLevelMediaCommand(QUndoCommand):
    """Snapshot-based undo for the root's level pictures and spawn points (TerrainEntity.level_media).
    Nothing regenerates: only `media_changed` is emitted. Edits sharing a `group` token (one value
    drag in the Level Media panel) merge into one step."""

    ID = 0x4C4D

    def __init__(self, root, old, new, text="Edit Level Media", group=None):
        super().__init__(text)
        self.root = root
        self.old = old          # LevelMedia.snapshot()
        self.new = new
        self.group = group

    def id(self):
        return self.ID

    def mergeWith(self, other):
        if self.group is None or other.group != self.group or other.root is not self.root:
            return False
        self.new = other.new
        return True

    def _apply(self, snap):
        self.root.level_media.restore(snap)
        self.root.media_changed.emit()

    def redo(self):
        self._apply(self.new)

    def undo(self):
        self._apply(self.old)


class EditRoadDataCommand(QUndoCommand):
    """Snapshot-based undo for hand-placed road data (RoadNetworkEntity.manual)."""

    def __init__(self, entity, old_data, new_data, text="Edit Roads"):
        super().__init__(text)
        import copy
        self.entity = entity
        self.old_data = copy.deepcopy(old_data)
        self.new_data = copy.deepcopy(new_data)

    def redo(self):
        self.entity.set_manual_data(self.new_data)

    def undo(self):
        self.entity.set_manual_data(self.old_data)


class EditSettlementDataCommand(EditRoadDataCommand):
    """Snapshot-based undo for a Settlement node's hand-placed sites (SettlementEntity.manual)."""

    def __init__(self, entity, old_data, new_data, text="Edit Sites"):
        super().__init__(entity, old_data, new_data, text)


class EditPropsDataCommand(EditRoadDataCommand):
    """Snapshot-based undo for a Props node's hand-placed objects (PropsEntity.manual)."""

    def __init__(self, entity, old_data, new_data, text="Edit Props"):
        super().__init__(entity, old_data, new_data, text)
