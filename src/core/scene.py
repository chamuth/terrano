import numpy as np
from src.core.backend import xp, ndimage, to_cpu, to_device, synchronize
from src.filters.erosion import ErosionParams
from PIL import Image
import hashlib
import math
import os
import uuid
from enum import Enum
from PyQt6.QtCore import QObject, pyqtSignal


class ProcessCancelled(Exception):
    """Raised inside Entity.process when the caller's cancel check returns True."""


def _make_version(entity_id, key):
    """Deterministic version id for the data state produced by `entity_id` under `key`."""
    return hashlib.blake2b(repr((entity_id, key)).encode(), digest_size=16).hexdigest()


def _blend(heightmap, result, mask):
    """Write `result` into `heightmap` in place, weighted by `mask` when present."""
    if mask is not None:
        heightmap[:] = heightmap * (1.0 - mask) + result * mask
    else:
        heightmap[:] = result


class EntityType(Enum):
    ROOT = 0
    GENERATOR = 1
    FILTER = 2
    MASK = 3
    ROAD = 4
    FOLIAGE = 5
    GROUND_COVER = 6
    WATER = 7
    ROADSIDE = 8
    SETTLEMENT = 9
    BUILDINGS = 10
    PROPS = 11
    AMBIENCE = 12

class Entity(QObject):
    # Signal when properties change so Inspector/Viewport can update
    changed = pyqtSignal()
    renamed = pyqtSignal() # Signal specifically for renaming (no recompute needed)
    structure_changed = pyqtSignal() # When children are added/removed
    status_changed = pyqtSignal(object) # Emit self when is_dirty changes

    def __init__(self, name="Entity", parent=None, entity_type=EntityType.ROOT):
        super().__init__()
        self.id = str(uuid.uuid4())
        self._name = name
        self.entity_type = entity_type
        self._parent = None
        self._children = []
        
        # Track if user has manually renamed this entity
        self._has_custom_name = False
        
        # _enabled is now redundant with properties["Enabled"], but helpful for quick access
        # However, plan says "Add property" so UI can see it.
        # We'll sync them.
        
        # Generic Properties Dictionary using a custom schema
        # { "prop_name": { "type": float, "value": 1.0, "min": 0, "max": 100, "options": [] } }
        self.properties = {}
        self.ranges = {}   # Min property name -> (label, min name, max name): one two-handle row in the Inspector
        
        # Add Enabled Property (default True)
        self.define_property("Enabled", bool, True)

        if parent:
            self.set_parent(parent)

        # Caching (in memory only).
        # _revision changes whenever an output-affecting property changes; together with the
        # incoming data version it forms the cache key, so results are reused only when
        # neither the input nor this node's settings changed.
        self.is_dirty = True
        self._dirty_epoch = 0
        self._revision = 0
        self._self_cache = None  # (key, output array of this node's own on_process)
        self.cache_dir = os.path.join(os.getcwd(), ".cache")

    def set_cache_dir(self, directory, recursive=True):
        """Record the project cache directory (kept for project bookkeeping; nothing is written)."""
        self.cache_dir = directory
        if recursive:
            for child in self._children:
                child.set_cache_dir(directory, recursive=True)

    def mark_dirty(self):
        # Emitting `changed` also dirties ancestors: each parent listens via on_child_changed.
        self._dirty_epoch += 1
        self.changed.emit()
        if not self.is_dirty:
            self.is_dirty = True
            self.status_changed.emit(self)

    def _set_clean(self, epoch):
        """Clear the dirty flag unless the entity was edited again while it was processing."""
        if self.is_dirty and self._dirty_epoch == epoch:
            self.is_dirty = False
            self.status_changed.emit(self)

    def invalidate(self):
        """Force recomputation of this node's own output (e.g. after external data changed)."""
        self._revision += 1
        self.mark_dirty()

    @property
    def name(self):
        return self._name
        
    @name.setter
    def name(self, value):
        if self._name != value:
            self._name = value
            self._has_custom_name = True
            self.renamed.emit()
            
    def set_name_automatic(self, new_name):
        """Sets name ONLY if user hasn't customized it."""
        if not self._has_custom_name and self._name != new_name:
            self._name = new_name
            self.renamed.emit()

    def set_parent(self, parent):
        if self._parent == parent:
            return

        if self._parent:
            self._parent.remove_child(self)
        
        self._parent = parent
        if self._parent:
            self._parent.add_child(self)
    
    def add_child(self, child, index=-1):
        if child not in self._children:
            if index != -1 and 0 <= index <= len(self._children):
                self._children.insert(index, child)
            else:
                self._children.append(child)
            child._parent = self
            
            try:
                child.changed.connect(self.on_child_changed)
                child.structure_changed.connect(self.on_child_structure_changed)
            except:
                pass
                
            # Propagate cache dir
            child.set_cache_dir(self.cache_dir, recursive=True)
            
            self.mark_dirty()
            self.structure_changed.emit()
            
    def remove_child(self, child):
        if child in self._children:
            # Disconnect bubbling
            try:
                child.changed.disconnect(self.on_child_changed)
                child.structure_changed.disconnect(self.on_child_structure_changed)
            except:
                pass

            self._children.remove(child)
            child._parent = None
            self.mark_dirty()
            self.structure_changed.emit()

    def on_child_changed(self):
        self.mark_dirty()

    def on_child_structure_changed(self):
        # Bubble up structure changes
        self.structure_changed.emit()

    def get_children(self):
        return self._children

    def preceding(self, entity_type):
        """
        Enabled entities of `entity_type` processed before this one: a pre-order walk from the
        root that stops at self and skips disabled subtrees. Leaf nodes use it to read the
        results of earlier nodes (e.g. roads, water, foliage).
        """
        root = self
        while root._parent is not None:
            root = root._parent
        found = []

        def walk(e):
            if e is self:
                return True
            if not e.get_property("Enabled"):
                return False
            if e.entity_type == entity_type:
                found.append(e)
            for c in list(e._children):
                if walk(c):
                    return True
            return False

        walk(root)
        return found

    def process(self, input_heightmap, mask=None, terrain_size=1000.0, input_version=None,
                mask_version=None, cancel=None):
        """
        Recursive processing pipeline.

        input_heightmap: Input array. Never mutated; nodes work on a copy.
        mask: The current scoped mask (from an ancestor MaskEntity), or None.
        terrain_size: Physical size.
        input_version: Deterministic id of the input data state. None means "unknown",
            which disables caching for this node and everything downstream.
        mask_version: Deterministic id of `mask` (None when unknown or no mask).
        cancel: Optional callable; when it returns True, ProcessCancelled is raised.

        Returns: (output_heightmap, output_version). Returned arrays may be cache entries,
        so callers must copy before mutating.
        """
        if cancel is not None and cancel():
            raise ProcessCancelled()

        if not self.get_property("Enabled"):
            return input_heightmap, input_version

        # Capture state up front: edits made while we compute must not be marked as cached.
        epoch = self._dirty_epoch
        shape = tuple(input_heightmap.shape) if input_heightmap is not None else None
        key = (input_version, mask_version, self._revision, float(terrain_size), shape) + self.cache_inputs()
        cacheable = input_version is not None and (mask is None or mask_version is not None)

        if cacheable and self._self_cache is not None and self._self_cache[0] == key:
            current_heightmap = self._self_cache[1]
        else:
            if input_heightmap is not None:
                current_heightmap = to_device(input_heightmap).copy()
                self._cancel = cancel  # lets long on_process loops call check_cancelled()
                # Versions of this run's inputs, for nodes keeping finer-grained caches
                self._process_input_version = input_version if cacheable else None
                self._process_mask_version = mask_version if cacheable else None
                try:
                    self.on_process(current_heightmap, mask, terrain_size)
                finally:
                    self._cancel = None
            else:
                current_heightmap = None
            self._self_cache = (key, current_heightmap) if cacheable else None

        current_version = _make_version(self.id, key) if cacheable else None

        # Children are applied in order, each on the previous one's output.
        # Iterate over a snapshot: the UI thread may edit the tree while we run.
        for child in list(self._children):
            current_heightmap, current_version = child.process(
                current_heightmap, mask, terrain_size, current_version, mask_version, cancel)

        self._set_clean(epoch)
        return current_heightmap, current_version

    def on_process(self, heightmap, mask, terrain_size):
        pass

    def cache_inputs(self):
        """Extra inputs of on_process that the heightmap / mask versions don't capture (a tuple for
        the cache key), e.g. Keep Out masks earlier in the stack."""
        return ()

    def get_extra_data(self):
        """Non-property state to serialize (JSON-compatible), or None."""
        return None

    def set_extra_data(self, data):
        """Restore state returned by get_extra_data()."""
        pass

    def prepare_load(self, properties, data):
        """Called by the serializer before saved property values are set (properties: the saved values,
        data: the saved extra data or None), e.g. to define dynamic properties first."""
        pass

    def check_cancelled(self):
        """For iterative on_process implementations: abort if the current run was cancelled."""
        cancel = getattr(self, "_cancel", None)
        if cancel is not None and cancel():
            raise ProcessCancelled()

    def define_property(self, name, dtype, value, min_val=None, max_val=None, options=None, group="General",
                        affects_output=True, resource=None, multi=False, label=None):
        """
        label: the text the Inspector shows (default: the name), e.g. "Coverage %" for "L3 Coverage %".
        resource: for str properties that name a BeamNG asset, the accepted asset kind(s) as in
        src/assets/catalog.spec_kinds ("forest_item", "terrain_material", "decal_material", "material",
        "shape|forest_item"). The value stays a plain string (comma-separated when multi=True); the
        inspector shows a resource picker with validation instead of a text box.
        """
        self.properties[name] = {
            "type": dtype,
            "value": value,
            "min": min_val,
            "max": max_val,
            "options": options, # For Dropdowns (list of strings)
            "visible": True,
            "group": group,
            # False for UI/export-only settings, so changing them doesn't invalidate the cache
            "affects_output": affects_output and group != "Export Settings",
            "resource": resource,
            "multi": multi,
            "label": label,
        }

    def undefine_property(self, name):
        self.properties.pop(name, None)
        for k, (_label, lo, hi) in list(self.ranges.items()):
            if name in (lo, hi):
                del self.ranges[k]

    def define_range(self, label, lo_name, hi_name):
        """Show two numeric properties as one Min .. Max row (RangeField) in the Inspector."""
        self.ranges[lo_name] = (label, lo_name, hi_name)

    def property_default(self, name):
        """Default of a property the class doesn't define on a fresh instance (dynamic ones), or None."""
        return None

    def set_property(self, name, value):
        if name in self.properties:
            self.properties[name]["value"] = value
            if self.properties[name]["affects_output"]:
                self._revision += 1
            self.on_property_changed(name, value)
            self.mark_dirty()
            
    def set_property_visible(self, name, visible):
        if name in self.properties:
            if self.properties[name].get("visible", True) != visible:
                self.properties[name]["visible"] = visible
                self.changed.emit() # Rebuild inspector
    
    def get_property(self, name):
        return self.properties[name]["value"]
        
    def on_property_changed(self, name, value):
        pass


class TerrainEntity(Entity):
    media_changed = pyqtSignal()     # level_media edited (pictures, spawn points): nothing regenerates

    def __init__(self):
        super().__init__("Terrain", entity_type=EntityType.ROOT)
        # Resolution as options
        self.define_property("Resolution", str, "512", options=["512", "1024", "2048", "4096"], group="Dimensions")
        self.define_property("Size", float, 1000.0, 100.0, 10000.0, group="Dimensions") # Physical Size
        self.define_property("Base Height", float, 0.0, -1000.0, 1000.0, group="General")
        
        # Export Settings (hidden from inspector by default)
        self.define_property("Export Resolution", str, "2048", options=["512", "1024", "2048", "4096", "8192"], group="Export Settings")
        self.define_property("Export Format", str, "TIFF (32-bit)", options=["TIFF (32-bit)", "PNG (16-bit)", "JPEG (8-bit)", "OBJ Mesh"], group="Export Settings")
        self.define_property("Export Filename", str, "", group="Export Settings")  # Empty = use entity ID
        self.define_property("Export Directory", str, "output", group="Export Settings")
        
        # Hide export settings from inspector
        self.set_property_visible("Export Resolution", False)
        self.set_property_visible("Export Format", False)
        self.set_property_visible("Export Filename", False)
        self.set_property_visible("Export Directory", False)

        # Last File > Create BeamNG Level settings (title, id, output, content), saved with the project
        self.beamng_level = {}
        # Hand-picked level pictures and spawn points (src/core/level_media.py), saved with the project
        from src.core.level_media import LevelMedia
        self.level_media = LevelMedia()

    def get_extra_data(self):
        data = {}
        if self.beamng_level:
            data["beamng_level"] = dict(self.beamng_level)
        if not self.level_media.is_empty():
            data["level_media"] = self.level_media.to_data()
        return data or None

    def set_extra_data(self, data):
        from src.core.level_media import LevelMedia
        level = (data or {}).get("beamng_level")
        self.beamng_level = dict(level) if isinstance(level, dict) else {}
        self.level_media = LevelMedia.from_data((data or {}).get("level_media"))

    def save_data(self, project_path):
        self.level_media.save(project_path)

    def load_data(self, project_path):
        self.level_media.load(project_path)

    def on_process(self, heightmap, mask, terrain_size):
        # Base terrain just clears the heightmap to base height
        # But commonly Generators will overwrite this immediately.
        # If no generators, we likely want a flat plane.
        
        # Note: Resolution change handling usually is done at the worker/engine level
        # before processing starts, to resize the array.
        
        base = self.get_property("Base Height")
        # We assume heightmap is already allocated to correct size by the Engine
        heightmap[:] = base

    def on_property_changed(self, name, value):
        if name == "Resolution":
            # Engine needs to know to resize
            pass


class GeneratorEntity(Entity):
    def __init__(self, name="Generator"):
        super().__init__(name, entity_type=EntityType.GENERATOR)
        self.define_property("Type", str, "Perlin Noise", options=[
            "Perlin Noise", "Simplex Noise", "Gabor Noise", "Alligator Noise", 
            "Voronoi", "Pattern", "Constant"
        ], group="General")
        
        # Check if name is generic, if so, auto-name immediately
        if name in ["Generator", "New Generator"]:
            self.set_name_automatic("Perlin Noise")
            
        self.define_property("Strength", float, 1.0, 0.0, 1.0, group="General")
        self.define_property("Operation", str, "Add", options=["Add", "Subtract", "Replace", "Multiply"], group="General")
        
        # Common properties (Perlin, Simplex)
        self.define_property("Scale", float, 100.0, 10.0, 1000.0, group="Fractal Settings")
        self.define_property("Octaves", int, 6, 1, 12, group="Fractal Settings")
        self.define_property("Persistence", float, 0.5, 0.0, 1.0, group="Fractal Settings")
        self.define_property("Lacunarity", float, 2.0, 1.0, 4.0, group="Fractal Settings")
        self.define_property("Perlin Style", str, "Standard", options=["Standard", "Billowy", "Ridged", "Plateau"], group="Fractal Settings")
        self.define_property("Amplitude", float, 50.0, 0.0, 1000.0, group="General")
        self.define_property("Seed", int, 42, 0, 99999, group="General")
        self.define_property("Height Offset", float, 0.0, -500.0, 500.0, group="General")
        
        # Gabor properties
        self.define_property("Gabor Frequency", float, 0.05, 0.01, 0.2, group="Gabor Settings")
        self.define_property("Gabor Orientation", float, 0.0, -180.0, 180.0, group="Gabor Settings")
        self.define_property("Gabor Bandwidth", float, 1.0, 0.1, 5.0, group="Gabor Settings")
        self.define_property("Gabor Impulses", int, 50, 10, 200, group="Gabor Settings")
        
        # Alligator properties
        self.define_property("Alligator Scale", float, 100.0, 10.0, 500.0, group="Alligator Settings")
        self.define_property("Alligator Jitter", float, 1.0, 0.0, 1.0, group="Alligator Settings")
        
        # Voronoi properties
        self.define_property("Voronoi Scale", float, 100.0, 10.0, 500.0, group="Voronoi Settings")
        self.define_property("Voronoi Metric", str, "F1", options=["F1", "F2", "F2-F1"], group="Voronoi Settings")
        self.define_property("Distance Type", str, "euclidean", options=["euclidean", "manhattan", "chebyshev"], group="Voronoi Settings")
        self.define_property("Invert Voronoi", bool, False, group="Voronoi Settings")
        
        # Pattern properties
        self.define_property("Pattern Type", str, "Linear Ramp", options=["Linear Ramp", "Radial", "Grid", "Checker"], group="Pattern Settings")
        self.define_property("Pattern Direction", float, 0.0, -180.0, 180.0, group="Pattern Settings")
        self.define_property("Pattern Center X", float, 0.5, 0.0, 1.0, group="Pattern Settings")
        self.define_property("Pattern Center Y", float, 0.5, 0.0, 1.0, group="Pattern Settings")
        self.define_property("Pattern Frequency", float, 4.0, 1.0, 20.0, group="Pattern Settings")
        
        # Initial Update
        self.update_property_visibility()

    def on_property_changed(self, name, value):
        if name == "Type":
            self.update_property_visibility()
            self.set_name_automatic(value)

    def update_property_visibility(self):
        gen_type = self.get_property("Type")
        
        # Common
        self.set_property_visible("Strength", True)
        self.set_property_visible("Operation", True)
        self.set_property_visible("Seed", gen_type != "Constant" and gen_type != "Pattern")
        self.set_property_visible("Amplitude", gen_type != "Constant")
        self.set_property_visible("Height Offset", True)
        
        # Perlin / Simplex
        is_fractal = gen_type in ["Perlin Noise", "Simplex Noise"]
        self.set_property_visible("Scale", is_fractal)
        self.set_property_visible("Octaves", is_fractal)
        self.set_property_visible("Persistence", is_fractal)
        self.set_property_visible("Lacunarity", is_fractal)
        # Style only for Perlin
        self.set_property_visible("Perlin Style", gen_type == "Perlin Noise")
        
        # Gabor
        is_gabor = gen_type == "Gabor Noise"
        self.set_property_visible("Gabor Frequency", is_gabor)
        self.set_property_visible("Gabor Orientation", is_gabor)
        self.set_property_visible("Gabor Bandwidth", is_gabor)
        self.set_property_visible("Gabor Impulses", is_gabor)
        
        # Alligator
        is_alligator = gen_type == "Alligator Noise"
        self.set_property_visible("Alligator Scale", is_alligator)
        self.set_property_visible("Alligator Jitter", is_alligator)
        
        # Voronoi
        is_voronoi = gen_type == "Voronoi"
        self.set_property_visible("Voronoi Scale", is_voronoi)
        self.set_property_visible("Voronoi Metric", is_voronoi)
        self.set_property_visible("Distance Type", is_voronoi)
        self.set_property_visible("Invert Voronoi", is_voronoi)
        
        # Pattern
        is_pattern = gen_type == "Pattern"
        self.set_property_visible("Pattern Type", is_pattern)
        self.set_property_visible("Pattern Direction", is_pattern)
        self.set_property_visible("Pattern Center X", is_pattern)
        self.set_property_visible("Pattern Center Y", is_pattern)
        self.set_property_visible("Pattern Frequency", is_pattern)

    def on_process(self, heightmap, mask, terrain_size):
        gen_type = self.get_property("Type")
        op = self.get_property("Operation")
        strength = self.get_property("Strength")
        
        # Ensure correct backend array initialization
        generated = xp.zeros_like(heightmap)
        
        # Temporary var to hold raw generator output (likely NumPy)
        raw_generated = None
        
        if gen_type == "Perlin Noise":
            from src.generators.perlin_noise import PerlinNoiseGenerator
            scale = self.get_property("Scale")
            octaves = self.get_property("Octaves")
            pers = self.get_property("Persistence")
            lac = self.get_property("Lacunarity")
            seed = self.get_property("Seed")
            amp = self.get_property("Amplitude")
            offset = self.get_property("Height Offset")
            style = self.get_property("Perlin Style")
            
            gen = PerlinNoiseGenerator(scale, octaves, pers, lac, seed, amp, style)
            # Generators usually return numpy array.
            raw_generated = gen.generate(heightmap.shape[0], terrain_size) + offset
            
        elif gen_type == "Simplex Noise":
            from src.generators.noise_library import SimplexNoiseGenerator
            scale = self.get_property("Scale")
            octaves = self.get_property("Octaves")
            pers = self.get_property("Persistence")
            lac = self.get_property("Lacunarity")
            seed = self.get_property("Seed")
            amp = self.get_property("Amplitude")
            offset = self.get_property("Height Offset")
            
            gen = SimplexNoiseGenerator(scale, octaves, pers, lac, seed, amp)
            raw_generated = gen.generate(heightmap.shape[0], terrain_size) + offset
            
        elif gen_type == "Gabor Noise":
            from src.generators.noise_library import GaborNoiseGenerator
            freq = self.get_property("Gabor Frequency")
            orient = self.get_property("Gabor Orientation")
            bandwidth = self.get_property("Gabor Bandwidth")
            impulses = self.get_property("Gabor Impulses")
            seed = self.get_property("Seed")
            amp = self.get_property("Amplitude")
            
            gen = GaborNoiseGenerator(freq, orient, bandwidth, impulses, seed, amp)
            raw_generated = gen.generate(heightmap.shape[0], terrain_size)
            
        elif gen_type == "Alligator Noise":
            from src.generators.noise_library import AlligatorNoiseGenerator
            scale = self.get_property("Alligator Scale")
            jitter = self.get_property("Alligator Jitter")
            seed = self.get_property("Seed")
            amp = self.get_property("Amplitude")
            
            gen = AlligatorNoiseGenerator(scale, jitter, seed, amp)
            raw_generated = gen.generate(heightmap.shape[0], terrain_size)
            
        elif gen_type == "Voronoi":
            from src.generators.noise_library import VoronoiGenerator
            scale = self.get_property("Voronoi Scale")
            metric = self.get_property("Voronoi Metric")
            dist_type = self.get_property("Distance Type")
            seed = self.get_property("Seed")
            amp = self.get_property("Amplitude")
            invert = self.get_property("Invert Voronoi")
            
            gen = VoronoiGenerator(scale, metric, dist_type, seed, amp, invert)
            raw_generated = gen.generate(heightmap.shape[0], terrain_size)
            
        elif gen_type == "Pattern":
            from src.generators.noise_library import PatternGenerator
            pattern_type = self.get_property("Pattern Type")
            direction = self.get_property("Pattern Direction")
            center_x = self.get_property("Pattern Center X")
            center_y = self.get_property("Pattern Center Y")
            frequency = self.get_property("Pattern Frequency")
            amp = self.get_property("Amplitude")
            
            gen = PatternGenerator(pattern_type, direction, (center_x, center_y), frequency, amp)
            raw_generated = gen.generate(heightmap.shape[0], terrain_size)
            
        elif gen_type == "Constant":
            offset = self.get_property("Height Offset")
            # Fill directly on GPU if relevant
            generated[:] = offset
            
        # Move raw_generated to device
        if raw_generated is not None:
            generated = to_device(raw_generated)

        # Blend Logic
        # Apply mask
        eff_mask = mask if mask is not None else 1.0
        
        if op == "Replace":
            # Lerp: Current * (1 - strength*mask) + New * (strength*mask)
            alpha = strength * eff_mask
            heightmap[:] = heightmap * (1.0 - alpha) + generated * alpha
            
        elif op == "Add":
            heightmap += generated * strength * eff_mask
            
        elif op == "Subtract":
            heightmap -= generated * strength * eff_mask
            
        elif op == "Multiply":
            # Lerp towards multiply result
            # Target = Current * New
            target = heightmap * generated
            alpha = strength * eff_mask
            heightmap[:] = heightmap * (1.0 - alpha) + target * alpha



EROSION_PROPS = {
    "common": ["Erosion Strength", "Erosion Seed"],
    "fluvial": ["Valleys", "Valley Strength", "Drainage Exponent", "Valley Max Depth", "Sediment Fill",
                "Hillslope Softening", "Valley Iterations", "Valley Resolution"],
    "thermal": ["Talus Angle", "Debris Depth", "Thermal Strength", "Thermal Iterations"],
    "hydraulic": ["Gullies", "Rain", "Droplet Lifetime", "Inertia", "Sediment Capacity", "Erosion Rate",
                  "Deposition Rate", "Evaporation", "Brush Radius", "Gully Resolution"],
    "hardness": ["Hardness Source", "Hardness Influence", "Hardness Noise Scale"],
    "rain": ["Rain Source", "Rain Contrast", "Wind Azimuth", "Base Level %", "Inhibition"],
}
STRATA_PROPS = ["Strata Thickness", "Thickness Variation", "Dip", "Dip Azimuth", "Strata Warp", "Strata Warp Scale",
                "Hard Fraction", "Strata Contrast", "Strata Strength", "Strata Min Slope", "Strata Seed"]
SLUMP_PROPS = ["Repose Angle", "Entrainment", "Slump Iterations", "Slump Slope Min", "Slump Slope Max",
               "Slump Mode", "Quantization", "Slump Strength", "Slump Resolution", "Slump Seed"]
FLOW_WARP_PROPS = ["Flow Rain Amount", "Rain Density", "Feature Size", "Warp Distance", "Warp Iterations",
                   "Warp Strength", "Warp Resolution", "Warp Seed"]


class FilterEntity(Entity):
    def __init__(self, name="Filter"):
        super().__init__(name, entity_type=EntityType.FILTER)
        self.define_property("Type", str, "Erosion", options=[
            "Erosion", "Thermal", "Smooth", "Sharpen", 
            "Distort by Noise", "Terrace", "Clip", "River", "Strata", "Slump", "Flow Warp"
        ], group="General")
        
        # Check if name is generic, if so, auto-name immediately
        if name in ["Filter", "New Filter"]:
             self.set_name_automatic("Erosion")
        
        # Erosion (src/filters/erosion.py): valleys (stream power), talus, then droplet gullies
        d = ErosionParams()
        self.erosion_maps = None     # flow / erosion / deposition / debris maps of the last run
        g = "Erosion"
        self.define_property("Erosion Strength", float, d.strength, 0.0, 1.0, group=g)
        self.define_property("Erosion Seed", int, d.seed, 0, 99999, group=g)
        g = "Valleys (Fluvial)"
        self.define_property("Valleys", bool, d.fluvial, group=g)
        self.define_property("Valley Strength", float, d.channel_strength, 0.0, 5.0, group=g)
        self.define_property("Drainage Exponent", float, d.drainage_exponent, 0.3, 0.8, group=g)
        self.define_property("Valley Max Depth", float, d.max_depth, 1.0, 1000.0, group=g)
        self.define_property("Sediment Fill", float, d.sediment_fill, 0.0, 300.0, group=g)
        self.define_property("Hillslope Softening", float, d.softening, 0.0, 1.0, group=g)
        self.define_property("Valley Iterations", int, d.fluvial_iterations, 2, 60, group=g)
        self.define_property("Valley Resolution", str, str(d.fluvial_resolution),
                             options=["128", "256", "512"], group=g)
        g = "Talus (Thermal)"
        self.define_property("Talus", bool, d.thermal, group=g)
        self.define_property("Talus Angle", float, d.talus_angle, 10.0, 80.0, group=g)
        self.define_property("Debris Depth", float, d.debris_depth, 0.0, 100.0, group=g)
        self.define_property("Thermal Strength", float, d.thermal_strength, 0.0, 1.0, group=g)
        self.define_property("Thermal Iterations", int, d.thermal_iterations, 1, 300, group=g)
        g = "Gullies (Hydraulic)"
        self.define_property("Gullies", bool, d.hydraulic, group=g)
        self.define_property("Rain", float, d.rain, 0.0, 4.0, group=g)
        self.define_property("Droplet Lifetime", int, d.lifetime, 8, 256, group=g)
        self.define_property("Inertia", float, d.inertia, 0.0, 0.95, group=g)
        self.define_property("Sediment Capacity", float, d.capacity, 0.01, 4.0, group=g)
        self.define_property("Erosion Rate", float, d.erosion_rate, 0.0, 1.0, group=g)
        self.define_property("Deposition Rate", float, d.deposition_rate, 0.0, 1.0, group=g)
        self.define_property("Evaporation", float, d.evaporation, 0.0, 0.5, group=g)
        self.define_property("Brush Radius", float, d.brush_radius, 0.0, 8.0, group=g)
        self.define_property("Gully Resolution", str, str(d.hydraulic_resolution),
                             options=["512", "1024", "2048"], group=g)
        # Selective processing (Gaea / Houdini): rock hardness and where the rain falls
        from src.filters.erosion import HARDNESS_SOURCES, RAIN_SOURCES
        g = "Rock & Rain"
        self.define_property("Hardness Source", str, d.hardness_source, options=list(HARDNESS_SOURCES), group=g)
        self.define_property("Hardness Influence", float, d.hardness_influence, 0.0, 1.0, group=g)
        self.define_property("Hardness Noise Scale", float, d.hardness_scale, 10.0, 5000.0, group=g)
        self.define_property("Rain Source", str, d.rain_source, options=list(RAIN_SOURCES), group=g)
        self.define_property("Rain Contrast", float, d.rain_contrast, 0.0, 1.0, group=g)
        self.define_property("Wind Azimuth", float, d.wind_azimuth, 0.0, 360.0, group=g)
        self.define_property("Base Level %", float, d.base_level, 0.0, 100.0, group="Valleys (Fluvial)")
        self.define_property("Inhibition", float, d.inhibition, 0.0, 1.0, group="Valleys (Fluvial)")

        # Strata (src/filters/strata.py)
        from src.filters.strata import StrataParams
        from src.filters.slump import SlumpParams, MODES as SLUMP_MODES
        from src.filters.flow_warp import FlowWarpParams
        s, g = StrataParams(), "Strata"
        self.define_property("Strata Thickness", float, s.thickness, 0.5, 200.0, group=g)
        self.define_property("Thickness Variation", float, s.variation, 0.0, 0.95, group=g)
        self.define_property("Dip", float, s.dip, 0.0, 80.0, group=g)
        self.define_property("Dip Azimuth", float, s.dip_azimuth, 0.0, 360.0, group=g)
        self.define_property("Strata Warp", float, s.warp, 0.0, 200.0, group=g)
        self.define_property("Strata Warp Scale", float, s.warp_scale, 10.0, 5000.0, group=g)
        self.define_property("Hard Fraction", float, s.hard_fraction, 0.0, 1.0, group=g)
        self.define_property("Strata Contrast", float, s.contrast, 0.0, 1.0, group=g)
        self.define_property("Strata Strength", float, s.strength, 0.0, 1.0, group=g)
        self.define_property("Strata Min Slope", float, s.min_slope, 0.0, 60.0, group=g)
        self.define_property("Strata Seed", int, s.seed, 0, 99999, group=g)
        # Slump (src/filters/slump.py)
        s, g = SlumpParams(), "Slump"
        self.define_property("Repose Angle", float, s.repose, 5.0, 80.0, group=g)
        self.define_property("Entrainment", float, s.entrainment, 0.0, 1.0, group=g)
        self.define_property("Slump Iterations", int, s.iterations, 1, 100, group=g)
        self.define_property("Slump Slope Min", float, s.slope_min, 0.0, 90.0, group=g)
        self.define_property("Slump Slope Max", float, s.slope_max, 0.0, 90.0, group=g)
        self.define_range("Slope Band", "Slump Slope Min", "Slump Slope Max")
        self.define_property("Slump Mode", str, s.mode, options=list(SLUMP_MODES), group=g)
        self.define_property("Quantization", float, s.quantization, 0.05, 20.0, group=g)
        self.define_property("Slump Strength", float, s.strength, 0.0, 1.0, group=g)
        self.define_property("Slump Resolution", str, str(s.resolution), options=["256", "512", "1024"], group=g)
        self.define_property("Slump Seed", int, s.seed, 0, 99999, group=g)
        # Flow Warp (src/filters/flow_warp.py)
        s, g = FlowWarpParams(), "Flow Warp"
        self.define_property("Flow Rain Amount", float, s.rain_amount, 0.0, 10.0, group=g)
        self.define_property("Rain Density", float, s.rain_density, 0.0, 1.0, group=g)
        self.define_property("Feature Size", float, s.feature_size, 1.0, 1000.0, group=g)
        self.define_property("Warp Distance", float, s.warp_distance, 0.0, 500.0, group=g)
        self.define_property("Warp Iterations", int, s.iterations, 1, 50, group=g)
        self.define_property("Warp Strength", float, s.strength, 0.0, 1.0, group=g)
        self.define_property("Warp Resolution", str, str(s.resolution), options=["256", "512", "1024"], group=g)
        self.define_property("Warp Seed", int, s.seed, 0, 99999, group=g)

        # Smooth / Sharpen
        self.define_property("Smooth Sigma", float, 2.0, 0.1, 10.0, group="Smooth Settings")
        self.define_property("Sharpen Sigma", float, 2.0, 0.1, 10.0, group="Sharpen Settings")
        self.define_property("Sharpen Strength", float, 1.0, 0.0, 5.0, group="Sharpen Settings")
        
        # Distort by Noise
        self.define_property("Distort Noise Type", str, "Perlin", options=["Perlin", "Simplex", "Curl"], group="Distortion")
        self.define_property("Distort Amplitude", float, 10.0, 0.1, 100.0, group="Distortion")
        self.define_property("Distort Element Size", float, 50.0, 10.0, 500.0, group="Distortion")
        self.define_property("Distort Substeps", int, 3, 1, 10, group="Distortion")
        self.define_property("Distort Seed", int, 42, 0, 99999, group="Distortion")
        
        # Terrace
        self.define_property("Terrace Step Count", int, 10, 2, 50, group="Terracing")
        self.define_property("Terrace Smoothness", float, 0.1, 0.0, 1.0, group="Terracing")
        # Contours: fixed-height beds that follow the slope (paddies, tea benches) instead of the
        # whole height range split into Step Count bands
        self.define_property("Terrace Mode", str, "Step Count", options=["Step Count", "Contours"],
                             group="Terracing")
        self.define_property("Terrace Step Height", float, 1.5, 0.1, 100.0, group="Terracing")
        self.define_property("Terrace Riser Width", float, 1.0, 0.0, 50.0, group="Terracing")
        self.define_property("Terrace Bund Height", float, 0.0, 0.0, 2.0, group="Terracing")
        self.define_property("Terrace Contour Smoothing", float, 10.0, 0.0, 200.0, group="Terracing")
        
        # Clip
        self.define_property("Clip Min Height", float, -100.0, -1000.0, 1000.0, group="Clipping")
        self.define_property("Clip Max Height", float, 100.0, -1000.0, 1000.0, group="Clipping")
        self.define_range("Clip Height", "Clip Min Height", "Clip Max Height")
        self.define_property("Clip Soft Strength", float, 0.2, 0.0, 1.0, group="Clipping")
        self.define_property("Use Min Clip", bool, False, group="Clipping")
        self.define_property("Use Max Clip", bool, False, group="Clipping")
        
        # River
        self.define_property("River Threshold", float, 100.0, 1.0, 10000.0, group="River Settings")
        self.define_property("River Strength", float, 5.0, 0.1, 50.0, group="River Settings")
        self.define_property("River Width", float, 1.0, 0.0, 10.0, group="River Settings")

        # Initial Update
        self.update_visibility()

    def on_property_changed(self, name, value):
        if name == "Type":
            self.update_visibility()
            self.set_name_automatic(value)
        elif name == "Terrace Mode":
            self.update_visibility()

    def update_visibility(self):
        f_type = self.get_property("Type")
        
        # Erosion: all stages; Thermal: the talus stage only
        is_erosion = (f_type == "Erosion")
        is_thermal = (f_type == "Thermal")
        for name in EROSION_PROPS["common"] + EROSION_PROPS["thermal"]:
            self.set_property_visible(name, is_erosion or is_thermal)
        for name in EROSION_PROPS["fluvial"] + EROSION_PROPS["hydraulic"] + ["Talus"] + EROSION_PROPS["rain"]:
            self.set_property_visible(name, is_erosion)
        for name in EROSION_PROPS["hardness"]:
            self.set_property_visible(name, is_erosion or is_thermal)
        for names, t in ((STRATA_PROPS, "Strata"), (SLUMP_PROPS, "Slump"), (FLOW_WARP_PROPS, "Flow Warp")):
            for name in names:
                self.set_property_visible(name, f_type == t)

        # Distortion
        is_distort = (f_type == "Distort by Noise")
        self.set_property_visible("Distort Noise Type", is_distort)
        self.set_property_visible("Distort Amplitude", is_distort)
        self.set_property_visible("Distort Element Size", is_distort)
        self.set_property_visible("Distort Substeps", is_distort)
        self.set_property_visible("Distort Seed", is_distort)
        
        # Terrace
        is_terrace = (f_type == "Terrace")
        contours = is_terrace and self.get_property("Terrace Mode") == "Contours"
        self.set_property_visible("Terrace Mode", is_terrace)
        self.set_property_visible("Terrace Step Count", is_terrace and not contours)
        self.set_property_visible("Terrace Smoothness", is_terrace)
        for name in ("Terrace Step Height", "Terrace Riser Width", "Terrace Bund Height",
                     "Terrace Contour Smoothing"):
            self.set_property_visible(name, contours)
        
        # Clip
        is_clip = (f_type == "Clip")
        self.set_property_visible("Clip Min Height", is_clip)
        self.set_property_visible("Clip Max Height", is_clip)
        self.set_property_visible("Clip Soft Strength", is_clip)
        self.set_property_visible("Use Min Clip", is_clip)
        self.set_property_visible("Use Max Clip", is_clip)
        
        # Smooth
        is_smooth = (f_type == "Smooth")
        self.set_property_visible("Smooth Sigma", is_smooth)
        
        # Sharpen
        is_sharpen = (f_type == "Sharpen")
        self.set_property_visible("Sharpen Sigma", is_sharpen)
        self.set_property_visible("Sharpen Strength", is_sharpen)
        
        # River
        is_river = (f_type == "River")
        self.set_property_visible("River Threshold", is_river)
        self.set_property_visible("River Strength", is_river)
        self.set_property_visible("River Width", is_river)
        
    def erosion_params(self):
        """ErosionParams from the properties (the Thermal type runs the talus stage only)."""
        g = self.get_property
        thermal_only = g("Type") == "Thermal"
        return ErosionParams(
            strength=g("Erosion Strength"), seed=g("Erosion Seed"),
            fluvial=g("Valleys") and not thermal_only, channel_strength=g("Valley Strength"),
            drainage_exponent=g("Drainage Exponent"), max_depth=g("Valley Max Depth"),
            sediment_fill=g("Sediment Fill"), softening=g("Hillslope Softening"),
            fluvial_iterations=g("Valley Iterations"), fluvial_resolution=int(g("Valley Resolution")),
            thermal=g("Talus") or thermal_only, talus_angle=g("Talus Angle"), debris_depth=g("Debris Depth"),
            thermal_strength=g("Thermal Strength"), thermal_iterations=g("Thermal Iterations"),
            hydraulic=g("Gullies") and not thermal_only, rain=g("Rain"), lifetime=g("Droplet Lifetime"),
            inertia=g("Inertia"), capacity=g("Sediment Capacity"), erosion_rate=g("Erosion Rate"),
            deposition_rate=g("Deposition Rate"), evaporation=g("Evaporation"),
            brush_radius=g("Brush Radius"), hydraulic_resolution=int(g("Gully Resolution")),
            hardness_source=g("Hardness Source"), hardness_influence=g("Hardness Influence"),
            hardness_scale=g("Hardness Noise Scale"),
            rain_source=g("Rain Source") if not thermal_only else "Uniform", rain_contrast=g("Rain Contrast"),
            wind_azimuth=g("Wind Azimuth"), base_level=g("Base Level %"), inhibition=g("Inhibition"))

    def strata_params(self):
        from src.filters.strata import StrataParams
        g = self.get_property
        return StrataParams(thickness=g("Strata Thickness"), variation=g("Thickness Variation"), dip=g("Dip"),
                            dip_azimuth=g("Dip Azimuth"), warp=g("Strata Warp"), warp_scale=g("Strata Warp Scale"),
                            hard_fraction=g("Hard Fraction"), contrast=g("Strata Contrast"),
                            strength=g("Strata Strength"), min_slope=g("Strata Min Slope"), seed=g("Strata Seed"))

    def slump_params(self):
        from src.filters.slump import SlumpParams
        g = self.get_property
        return SlumpParams(repose=g("Repose Angle"), entrainment=g("Entrainment"), iterations=g("Slump Iterations"),
                           slope_min=g("Slump Slope Min"), slope_max=g("Slump Slope Max"), mode=g("Slump Mode"),
                           quantization=g("Quantization"), strength=g("Slump Strength"),
                           resolution=int(g("Slump Resolution")), seed=g("Slump Seed"))

    def flow_warp_params(self):
        from src.filters.flow_warp import FlowWarpParams
        g = self.get_property
        return FlowWarpParams(rain_amount=g("Flow Rain Amount"), rain_density=g("Rain Density"),
                              feature_size=g("Feature Size"), warp_distance=g("Warp Distance"),
                              iterations=g("Warp Iterations"), strength=g("Warp Strength"),
                              resolution=int(g("Warp Resolution")), seed=g("Warp Seed"))

    def cache_inputs(self):
        if self.get_property("Type") in ("Erosion", "Thermal") and \
                self.get_property("Hardness Source") == "Preceding Strata":
            # The strata hardness map isn't in the heightmap version when a mask scoped the Strata filter
            from src.core.foliage import preceding_erosion_maps
            m = preceding_erosion_maps(self).get("hardness")
            return (None if m is None else (m.shape, float(m.sum())),)
        return ()

    def on_process(self, heightmap, mask, terrain_size):
        f_type = self.get_property("Type")
        self.erosion_maps = None

        if f_type == "Strata":
            from src.filters.strata import strata
            result, hardness = strata(heightmap, terrain_size, self.strata_params(), mask)
            heightmap[:] = result
            self.erosion_maps = {"hardness": hardness}
            return
        if f_type == "Slump":
            from src.filters.slump import slump
            result, self.erosion_maps = slump(heightmap, terrain_size, self.slump_params(), mask,
                                              cancel=self.check_cancelled)
            heightmap[:] = result
            return
        if f_type == "Flow Warp":
            from src.filters.flow_warp import flow_warp
            result, self.erosion_maps = flow_warp(heightmap, terrain_size, self.flow_warp_params(), mask,
                                                  cancel=self.check_cancelled)
            heightmap[:] = result
            return

        if f_type == "River":
            from src.core.hydrology import fill_sinks, compute_flow_accumulation, carve_rivers
            
            # Flow is routed over the whole terrain; the mask only limits where carving applies.
            filled = fill_sinks(heightmap)
            acc = compute_flow_accumulation(filled)

            threshold = self.get_property("River Threshold")
            strength = self.get_property("River Strength")
            width = self.get_property("River Width")

            result = carve_rivers(heightmap, acc, threshold, strength, width)
            _blend(heightmap, result, mask)
            return

        if f_type in ("Erosion", "Thermal"):
            from src.filters.erosion import erode
            p = self.erosion_params()
            strata_map = None
            if p.hardness_source == "Preceding Strata":
                from src.core.foliage import preceding_erosion_maps
                strata_map = preceding_erosion_maps(self).get("hardness")
            result, self.erosion_maps = erode(heightmap, mask, terrain_size, p, cancel=self.check_cancelled,
                                              strata=strata_map)
            heightmap[:] = result

        elif f_type == "Smooth":
            sigma = self.get_property("Smooth Sigma")
            # Apply Gaussian Filter (using backend ndimage)
            smoothed = ndimage.gaussian_filter(heightmap, sigma=sigma)
            
            _blend(heightmap, smoothed, mask)
        
        elif f_type == "Sharpen":
            # Unsharp mask
            sigma = self.get_property("Sharpen Sigma")
            strength = self.get_property("Sharpen Strength")
            
            # Blurred version
            blurred = ndimage.gaussian_filter(heightmap, sigma=sigma)
            
            # Unsharp mask: Original + (Original - Blurred) * Strength
            mask_detail = heightmap - blurred
            sharpened = heightmap + mask_detail * strength
            
            _blend(heightmap, sharpened, mask)
        
        elif f_type == "Distort by Noise":
            from src.filters.terrain_filters import DistortByNoiseFilter
            noise_type = self.get_property("Distort Noise Type")
            amplitude = self.get_property("Distort Amplitude")
            element_size = self.get_property("Distort Element Size")
            substeps = self.get_property("Distort Substeps")
            seed = self.get_property("Distort Seed")
            
            filter_op = DistortByNoiseFilter(noise_type, amplitude, element_size, substeps, seed)
            result = filter_op.apply(heightmap, terrain_size)
            
            _blend(heightmap, result, mask)
        
        elif f_type == "Terrace":
            from src.filters.terrain_filters import TerraceFilter
            step_count = self.get_property("Terrace Step Count")
            smoothness = self.get_property("Terrace Smoothness")
            
            if self.get_property("Terrace Mode") == "Contours":
                from src.filters.terrain_filters import contour_terraces
                result = contour_terraces(heightmap, terrain_size, self.get_property("Terrace Step Height"),
                                          self.get_property("Terrace Riser Width"),
                                          self.get_property("Terrace Bund Height"),
                                          self.get_property("Terrace Contour Smoothing"))
                if smoothness > 0:
                    result = (1.0 - smoothness) * result + smoothness * heightmap
            else:
                filter_op = TerraceFilter(step_count, None, smoothness)
                result = filter_op.apply(heightmap, terrain_size)
            
            _blend(heightmap, result, mask)
        
        elif f_type == "Clip":
            from src.filters.terrain_filters import ClipFilter
            use_min = self.get_property("Use Min Clip")
            use_max = self.get_property("Use Max Clip")
            min_h = self.get_property("Clip Min Height") if use_min else None
            max_h = self.get_property("Clip Max Height") if use_max else None
            soft_strength = self.get_property("Clip Soft Strength")
            
            filter_op = ClipFilter(min_h, max_h, soft_strength)
            result = filter_op.apply(heightmap, terrain_size)
            
            _blend(heightmap, result, mask)


# Mask "Feature Type" options that read the maps of preceding Erosion filters
EROSION_FEATURES = {"Erosion Flow": "flow", "Erosion Wear": "erosion", "Erosion Deposition": "deposition",
                    "Erosion Debris": "debris", "Strata Hardness": "hardness"}
# ... and of preceding Settlement / Buildings nodes (0..1 coverage, e.g. lawns in towns, crops on fields)
SETTLEMENT_FEATURES = {"Settlement Area": "area", "Farmland": "fields", "Lot Pads": "pads"}
# ... and the carved surfaces of preceding Road Networks (0..1 coverage, e.g. rock gardens on trails)
ROAD_FEATURES = {"Road Surface": ("A+", "A", "B", "C"), "A Road Surface": ("A",), "B Road Surface": ("B",),
                 "C Road Surface": ("C",), "Mud Sections": "mud", "A+ Road Surface": ("A+",)}
# ... and the water of preceding Water nodes: 1 in the water and up to WATER_FEATURE_CORE m from it,
# fading to 0 at WATER_FEATURE_REACH m (the carved banks). Inverted, it keeps detail noise added after
# a Water node off the river beds and banks, which would bury the water or leave it floating.
WATER_FEATURES = ("Water",)
WATER_FEATURE_CORE = 4.0
WATER_FEATURE_REACH = 15.0


class MaskEntity(Entity):
    def __init__(self, name="Mask"):
        super().__init__(name, entity_type=EntityType.MASK)
        
        # Main Settings
        self.define_property("Type", str, "Primitive", options=["Primitive", "Draw", "Image", "Feature"], group="General")
        self.define_property("Opacity", float, 1.0, 0.0, 1.0, group="General")
        self.define_property("Blur", float, 0.0, 0.0, 100.0, group="General")
        self.define_property("Invert", bool, False, group="General")
        # Keep Out: Foliage, Roadside, Road Networks and terrain decals after this node leave the masked
        # area to hand-made content (it still scopes its own children as usual)
        self.define_property("Keep Out", bool, False, group="General")
        self.keep_out = None   # (effective mask, version) while Keep Out is on

        # Draw Settings
        self.define_property("Brush Size", float, 50.0, 1.0, 500.0, group="Draw Settings", affects_output=False)
        self.define_property("Brush Strength", float, 0.5, 0.0, 1.0, group="Draw Settings", affects_output=False)
        self.define_property("Brush Opacity", float, 1.0, 0.0, 1.0, group="Draw Settings", affects_output=False)
        self.define_property("Mask Resolution", int, 512, options=[512, 1024, 2048, 4096], group="Draw Settings")
        
        # Internal Data
        self.mask_data = None


        # Primitive Settings
        self.define_property("Primitive Shape", str, "Circle", options=["Circle", "Square"], group="Primitive Settings")
        self.define_property("Size", float, 500.0, 10.0, 2048.0, group="Primitive Settings")
        self.define_property("Falloff", float, 0.0, 0.0, 500.0, group="Primitive Settings")  # soft edge (m)
        self.define_property("X", float, 0.0, -2048.0, 2048.0, group="Primitive Settings")
        self.define_property("Y", float, 0.0, -2048.0, 2048.0, group="Primitive Settings")
        
        # Image Settings
        self.define_property("Image Path", str, "", group="Image Settings")

        # Feature Settings
        self.define_property("Feature Type", str, "Height", options=["Height", "Slope", "Curvature"] +
                             list(EROSION_FEATURES) + list(SETTLEMENT_FEATURES) + list(ROAD_FEATURES) +
                             list(WATER_FEATURES),
                             group="Feature Settings")
        self.define_property("Min Val", float, 0.0, -10000.0, 10000.0, group="Feature Settings")
        self.define_property("Max Val", float, 1000.0, -10000.0, 10000.0, group="Feature Settings")
        self.define_range("Value Range", "Min Val", "Max Val")
        self.define_property("Ramp", float, 0.0, 0.0, 1.0, group="Feature Settings")
        
        # Export Settings (hidden from inspector by default)
        self.define_property("Export Resolution", str, "2048", options=["512", "1024", "2048", "4096", "8192"], group="Export Settings")
        self.define_property("Export Format", str, "PNG (16-bit)", options=["TIFF (32-bit)", "PNG (16-bit)", "JPEG (8-bit)"], group="Export Settings")
        self.define_property("Export Filename", str, "", group="Export Settings")  # Empty = use entity ID
        self.define_property("Export Directory", str, "output", group="Export Settings")
        
        # Hide export settings from inspector
        self.set_property_visible("Export Resolution", False)
        self.set_property_visible("Export Format", False)
        self.set_property_visible("Export Filename", False)
        self.set_property_visible("Export Directory", False)
        
        # Initial visibility update
        self.update_visibility()

    def on_property_changed(self, name, value):
        if name == "Type":
            self.update_visibility()

    def update_visibility(self):
        m_type = self.get_property("Type")
        
        # Primitive
        show_prim = (m_type == "Primitive")
        self.set_property_visible("Primitive Shape", show_prim)
        self.set_property_visible("Size", show_prim)
        self.set_property_visible("Falloff", show_prim)
        self.set_property_visible("X", show_prim)
        self.set_property_visible("Y", show_prim)
        
        # Draw
        show_draw = (m_type == "Draw")
        self.set_property_visible("Brush Size", show_draw)
        self.set_property_visible("Brush Strength", show_draw)
        self.set_property_visible("Brush Opacity", show_draw)
        self.set_property_visible("Mask Resolution", show_draw)

        
        # Image
        show_img = (m_type == "Image")
        self.set_property_visible("Image Path", show_img)
        
        # Feature
        show_feat = (m_type == "Feature")
        self.set_property_visible("Feature Type", show_feat)
        self.set_property_visible("Min Val", show_feat)
        self.set_property_visible("Max Val", show_feat)
        self.set_property_visible("Ramp", show_feat)

    def process(self, input_heightmap, parent_mask=None, terrain_size=1000.0, input_version=None,
                mask_version=None, cancel=None):
        """
        A mask doesn't modify the heightmap itself: it narrows the mask context for its
        children. Only the (effective) mask is cached; children cache their own outputs.
        """
        if cancel is not None and cancel():
            raise ProcessCancelled()

        if not self.get_property("Enabled") or input_heightmap is None:
            return input_heightmap, input_version

        epoch = self._dirty_epoch
        # Only Feature masks read the heightmap; others are independent of upstream edits.
        uses_heightmap = self.get_property("Type") == "Feature"
        key = (input_version if uses_heightmap else None, mask_version, self._revision,
               float(terrain_size), tuple(input_heightmap.shape))
        if uses_heightmap and self.get_property("Feature Type") == "Lot Pads":
            # Props nodes without levelled pads pass the heightmap version through: key on their lots
            key += tuple((b.id, b.signature) for b in self.preceding(EntityType.BUILDINGS)
                         + self.preceding(EntityType.PROPS))
        cacheable = ((parent_mask is None or mask_version is not None)
                     and (input_version is not None or not uses_heightmap))

        if cacheable and self._self_cache is not None and self._self_cache[0] == key:
            effective_mask = self._self_cache[1]
        else:
            local_mask = self.generate_mask(input_heightmap, terrain_size)
            effective_mask = local_mask * parent_mask if parent_mask is not None else local_mask
            self._self_cache = (key, effective_mask) if cacheable else None

        effective_mask_version = _make_version(self.id, key) if cacheable else None
        self.keep_out = (effective_mask, effective_mask_version) if self.get_property("Keep Out") else None

        current_heightmap, current_version = input_heightmap, input_version
        for child in list(self._children):
            current_heightmap, current_version = child.process(
                current_heightmap, effective_mask, terrain_size, current_version,
                effective_mask_version, cancel)

        self._set_clean(epoch)
        return current_heightmap, current_version
            
    def erosion_feature(self, key, shape):
        """Max over the preceding Erosion / Thermal filters of their `key` map, resampled to `shape`."""
        out = xp.zeros(shape, xp.float32)
        for f in self.preceding(EntityType.FILTER):
            maps = getattr(f, "erosion_maps", None)
            if not maps or key not in maps:
                continue
            m = to_device(maps[key])
            if m.shape != tuple(shape):
                m = ndimage.zoom(m, (shape[0] / m.shape[0], shape[1] / m.shape[1]), order=1)
                m = m[:shape[0], :shape[1]]
                if m.shape != tuple(shape):
                    m = xp.pad(m, ((0, shape[0] - m.shape[0]), (0, shape[1] - m.shape[1])), mode="edge")
            out = xp.maximum(out, m.astype(xp.float32))
        return out

    def settlement_feature(self, key, shape, terrain_size):
        """0..1 coverage of the preceding settlements' footprints / fields, or the preceding Buildings
        nodes' pads, at `shape`."""
        n = int(shape[0])
        out = np.zeros((n, n), np.float32)
        if key in ("area", "fields"):
            from src.core.settlement import footprint_field, fields_field
            sites = [s for e in self.preceding(EntityType.SETTLEMENT) for s in getattr(e, "settlements", [])]
            if sites:
                out = footprint_field(sites, n, terrain_size) if key == "area" else fields_field(sites, n, terrain_size)
        else:
            for b in self.preceding(EntityType.BUILDINGS) + self.preceding(EntityType.PROPS):
                if len(getattr(b, "lots", ()) or ()):
                    out = np.maximum(out, b.lots.footprint_field(n, terrain_size, grow=0.0))
        return to_device(out[:shape[0], :shape[1]].astype(np.float32))

    def road_feature(self, classes, shape):
        """0..1 surface coverage of the roads of `classes` (a tuple of class names, or "mud") carved by
        preceding Road Networks, resampled to `shape`."""
        out = np.zeros(shape, np.float32)
        for r in self.preceding(EntityType.ROAD):
            if classes == "mud":
                # Mud sections of the roads (surface and shoulder)
                mm = getattr(r, "mud_mask", None)
                items = [("mud", None if mm is None else np.asarray(mm, np.float32) * 255.0)]
            else:
                items = (getattr(r, "road_masks", None) or {}).items()
            for cls, m in items:
                wanted = (classes,) if isinstance(classes, str) else tuple(classes)
                if cls not in wanted or m is None:
                    continue
                m = np.asarray(m, np.float32) / 255.0
                if m.shape != tuple(shape):
                    from scipy.ndimage import zoom
                    m = np.clip(zoom(m, (shape[0] / m.shape[0], shape[1] / m.shape[1]), order=1), 0.0, 1.0)
                out = np.maximum(out, m)
        return to_device(out)

    def water_feature(self, shape, terrain_size):
        """0..1: the water of preceding Water nodes and its banks (see WATER_FEATURE_CORE / _REACH)."""
        from src.core.water import water_distance
        dist = water_distance(self.preceding(EntityType.WATER), shape[0], terrain_size)
        if dist is None:
            return to_device(np.zeros(shape, np.float32))
        x = np.clip((dist - WATER_FEATURE_CORE) / (WATER_FEATURE_REACH - WATER_FEATURE_CORE), 0.0, 1.0)
        return to_device((1.0 - x * x * (3.0 - 2.0 * x)).astype(np.float32))

    def generate_mask(self, heightmap, terrain_size):
        # Allow passing shape tuple or full heightmap array
        if isinstance(heightmap, tuple):
             shape = heightmap
             hm_data = None
        else:
             shape = heightmap.shape
             hm_data = heightmap

        m_type = self.get_property("Type")
        h, w = shape
        # Calculate pixels per unit (assuming square pixels)
        # terrain_size is physical width
        pixels_per_unit = w / terrain_size
        
        mask = xp.zeros(shape, dtype=xp.float32)

        # --- GENERATION ---
        if m_type == "Primitive":
            shape_type = self.get_property("Primitive Shape")
            
            # Scale properties from physical to pixels
            size_px = self.get_property("Size") * pixels_per_unit
            x_px = self.get_property("X") * pixels_per_unit
            y_px = self.get_property("Y") * pixels_per_unit
            
            cx = w//2 + x_px
            cy = h//2 + y_px
            
            # Generate grid on device
            y = xp.arange(h).reshape(-1, 1)
            x = xp.arange(w).reshape(1, -1)
            
            # distance outside the shape's edge (px); Falloff fades the mask out over that many metres
            # with a smoothstep (0 = hard edge)
            if shape_type == "Circle":
                outside = xp.sqrt(((x - cx)**2 + (y - cy)**2).astype(xp.float32)) - size_px / 2
            else:
                outside = xp.maximum(xp.abs(x - cx), xp.abs(y - cy)).astype(xp.float32) - size_px / 2
            falloff_px = float(self.get_property("Falloff")) * pixels_per_unit
            if falloff_px > 0:
                t = xp.clip(1.0 - outside / xp.float32(falloff_px), 0.0, 1.0)
                mask = (t * t * (3.0 - 2.0 * t)).astype(xp.float32)
            else:
                mask = (outside <= 0).astype(xp.float32)
                
        elif m_type == "Image":
            path = self.get_property("Image Path")
            if path and os.path.exists(path):
                try:
                    img = Image.open(path).convert('L') # Grayscale
                    img = img.resize((w, h))
                    img_data = np.array(img, dtype=np.float32) / 255.0
                    mask = to_device(img_data)
                except Exception as e:
                    print(f"Error loading mask image: {e}")

        elif m_type == "Feature":
            if hm_data is None:
                # Fallback if no heightmap data provided
                return mask 
            
            f_type = self.get_property("Feature Type")
            min_v = self.get_property("Min Val")
            max_v = self.get_property("Max Val")
            
            # Needed for slope/curvature scaling
            dx = terrain_size / w if w > 0 else 1.0
            
            # Ensure hm_data is on device
            hm_data = to_device(hm_data)
            
            feature_map = xp.zeros_like(hm_data)
            
            if f_type == "Height":
                feature_map = hm_data
                
            elif f_type == "Slope":
                # Gradient magnitude
                # Scale by 1/dx to get dy/dx
                # xp.gradient returns a list of arrays (gradient along each axis)
                grads = xp.gradient(hm_data, dx)
                gy, gx = grads[0], grads[1]
                slope = xp.sqrt(gx**2 + gy**2)
                feature_map = slope
                
            elif f_type == "Curvature":
                # Laplacian
                feature_map = ndimage.laplace(hm_data) / (dx**2)

            if f_type in SETTLEMENT_FEATURES:
                mask = self.settlement_feature(SETTLEMENT_FEATURES[f_type], shape, terrain_size)
            elif f_type in ROAD_FEATURES:
                mask = self.road_feature(ROAD_FEATURES[f_type], shape)
            elif f_type in WATER_FEATURES:
                mask = self.water_feature(shape, terrain_size)
            elif f_type in EROSION_FEATURES:
                # Soft 0..1 map from the preceding Erosion filters, zero outside Min..Max
                emap = self.erosion_feature(EROSION_FEATURES[f_type], shape)
                mask = xp.where((emap >= min_v) & (emap <= max_v), emap, 0.0).astype(xp.float32)
            else:
                # Thresholding
                mask = ((feature_map >= min_v) & (feature_map <= max_v)).astype(xp.float32)
            
        elif m_type == "Draw":
            res = self.get_property("Mask Resolution")
            if self.mask_data is None:
                self.mask_data = xp.zeros((res, res), dtype=xp.float32)
                
            # Handle resolution change? 
            # For now, if size mismatches, we assume we should use what we have, 
            # or maybe resize mask_data?
            # Let's enforce mask_data to match property if it was just changed?
            # Complexity: Users might change res and lose data.
            # Best to keep data as is, and resize on consumption if needed.
            
            # Match output shape (h, w)
            if self.mask_data.shape != (h, w):
                # Resize
                zh = h / self.mask_data.shape[0]
                zw = w / self.mask_data.shape[1]
                mask = ndimage.zoom(self.mask_data, (zh, zw), order=1)
            else:
                mask = self.mask_data.copy()

            
        # --- POST PROCESSING ---
        
        # 1. Blur (Physical units)
        blur_amt_phys = self.get_property("Blur")
        if blur_amt_phys > 0:
            sigma = blur_amt_phys * pixels_per_unit
            mask = ndimage.gaussian_filter(mask, sigma=sigma)
            
        # 2. Invert
        if self.get_property("Invert"):
            mask = 1.0 - mask
            
        # 3. Opacity
        opacity = self.get_property("Opacity")
        mask = mask * opacity
        
        return mask

    def paint(self, world_x, world_z, radius, strength, opacity, erase=False, terrain_size=1000.0):
        res = self.get_property("Mask Resolution")
        if self.mask_data is None:
            self.mask_data = xp.zeros((res, res), dtype=xp.float32)
        elif self.mask_data.shape[0] != res:
            # Resize existing data if resolution property changed
            # (Simple resize for now)
            zoom_fac = res / self.mask_data.shape[0]
            self.mask_data = ndimage.zoom(self.mask_data, zoom_fac, order=1)
            
        h, w = self.mask_data.shape
        
        # Map World to Pixel
        # World: [-size/2, size/2] -> [0, w]
        x_px = (world_x + terrain_size/2) / terrain_size * w
        y_px = (world_z + terrain_size/2) / terrain_size * h
        r_px = radius / terrain_size * w
        
        # Create ROI
        roi_r = int(np.ceil(r_px))
        x0 = int(max(0, x_px - roi_r))
        x1 = int(min(w, x_px + roi_r + 1))
        y0 = int(max(0, y_px - roi_r))
        y1 = int(min(h, y_px + roi_r + 1))
        
        if x0 >= x1 or y0 >= y1: return
        
        # Grid
        # Optimization: Don't create full meshgrid if not needed?
        # ROI meshgrid is fast enough usually.
        y_grid, x_grid = xp.meshgrid(xp.arange(y0, y1), xp.arange(x0, x1), indexing='ij')
        dist_sq = (x_grid - x_px)**2 + (y_grid - y_px)**2
        
        # Soft Brush (Linear Falloff)
        # 1 at center, 0 at radius
        # dist = sqrt(dist_sq)
        # val = clip(1 - dist/r, 0, 1)
        
        dist = xp.sqrt(dist_sq)
        brush_val = xp.clip(1.0 - dist/r_px, 0.0, 1.0)
        
        # Apply Logic
        # Additive: value += strength * brush_val
        # But capped by opacity?
        # Let's say Opacity is the max value we can reach with this brush?
        # Or Opacity is global alpha?
        # Simple painting: Add
        
        change = brush_val * strength
        
        target = self.mask_data[y0:y1, x0:x1]
        
        if erase:
            target -= change
        else:
            target += change
            
        xp.clip(target, 0.0, 1.0, out=target)
        self.mask_data[y0:y1, x0:x1] = target

        # mask_data changed outside the property system: invalidate the cached mask
        self.invalidate()

    def save_data(self, project_path):
        if self.mask_data is not None:
            # Save as NPY
            filename = f"mask_{self.id}.npy"
            path = os.path.join(project_path, "masks")
            if not os.path.exists(path):
                os.makedirs(path, exist_ok=True)
                
            filepath = os.path.join(path, filename)
            
            # Ensure CPU
            data_cpu = to_cpu(self.mask_data)
            np.save(filepath, data_cpu)
            
    def load_data(self, project_path):
        filename = f"mask_{self.id}.npy"
        filepath = os.path.join(project_path, "masks", filename)
        if os.path.exists(filepath):
            try:
                data = np.load(filepath)
                # Convert to Float32
                data = data.astype(np.float32)
                self.mask_data = to_device(data)

                # Sync resolution property (also bumps the revision, invalidating the cache)
                self.set_property("Mask Resolution", data.shape[0])
                self.invalidate()
            except Exception as e:
                print(f"Failed to load mask data: {e}")

