"""
Export utilities for heightmaps, masks, and meshes.
Supports multiple formats (TIFF 32-bit, PNG 16-bit, JPEG 8-bit, OBJ mesh) and resolutions.
"""

import numpy as np
from PIL import Image
from scipy import ndimage
import os
from src.core.backend import to_cpu
from src.core.scene import EntityType


def resample_array(data, target_resolution):
    """
    Resample array to target resolution using high-quality interpolation.
    
    Args:
        data: 2D numpy array
        target_resolution: int, target size (assumes square)
    
    Returns:
        Resampled 2D numpy array
    """
    if data is None:
        return None
    
    # Ensure data is on CPU
    data = to_cpu(data)
    
    current_size = data.shape[0]
    if current_size == target_resolution:
        return data
    
    # Calculate zoom factor
    zoom_factor = target_resolution / current_size
    
    # Use high-quality spline interpolation
    resampled = ndimage.zoom(data, zoom_factor, order=3)
    
    return resampled


def export_heightmap(heightmap, filepath, resolution, format_str):
    """
    Export heightmap to file.
    
    Args:
        heightmap: 2D numpy array (heightmap data)
        filepath: str, output file path
        resolution: int, target resolution
        format_str: str, one of "TIFF (32-bit)", "PNG (16-bit)", "JPEG (8-bit)"
    
    Returns:
        tuple: (success: bool, message: str)
    """
    try:
        # Ensure data is on CPU
        data = to_cpu(heightmap)
        
        # Resample to target resolution
        data = resample_array(data, resolution)
        
        # Export based on format
        if format_str == "TIFF (32-bit)":
            # Save as 32-bit float TIFF (preserves full precision)
            img = Image.fromarray(data.astype(np.float32), mode='F')
            img.save(filepath, format='TIFF')
            
        elif format_str == "PNG (16-bit)":
            # Normalize to 0-65535 range for 16-bit PNG
            data_min = data.min()
            data_max = data.max()
            
            if data_max > data_min:
                normalized = (data - data_min) / (data_max - data_min) * 65535.0
            else:
                normalized = np.zeros_like(data)
            
            img = Image.fromarray(normalized.astype(np.uint16), mode='I;16')
            img.save(filepath, format='PNG')
            
        elif format_str == "JPEG (8-bit)":
            # Normalize to 0-255 range for 8-bit JPEG
            data_min = data.min()
            data_max = data.max()
            
            if data_max > data_min:
                normalized = (data - data_min) / (data_max - data_min) * 255.0
            else:
                normalized = np.zeros_like(data)
            
            img = Image.fromarray(normalized.astype(np.uint8), mode='L')
            img.save(filepath, format='JPEG', quality=95)
            
        else:
            return False, f"Unknown format: {format_str}"
        
        return True, f"Exported heightmap to {os.path.basename(filepath)}"
        
    except Exception as e:
        return False, f"Export failed: {str(e)}"


def export_mask(mask_data, filepath, resolution, format_str):
    """
    Export mask to file.
    
    Args:
        mask_data: 2D numpy array (mask data, 0-1 range)
        filepath: str, output file path
        resolution: int, target resolution
        format_str: str, one of "TIFF (32-bit)", "PNG (16-bit)", "JPEG (8-bit)"
    
    Returns:
        tuple: (success: bool, message: str)
    """
    try:
        # Ensure data is on CPU
        data = to_cpu(mask_data)
        
        # Resample to target resolution
        data = resample_array(data, resolution)
        
        # Ensure 0-1 range
        data = np.clip(data, 0.0, 1.0)
        
        # Export based on format
        if format_str == "TIFF (32-bit)":
            # Save as 32-bit float TIFF
            img = Image.fromarray(data.astype(np.float32), mode='F')
            img.save(filepath, format='TIFF')
            
        elif format_str == "PNG (16-bit)":
            # Convert to 16-bit PNG
            normalized = (data * 65535.0).astype(np.uint16)
            img = Image.fromarray(normalized, mode='I;16')
            img.save(filepath, format='PNG')
            
        elif format_str == "JPEG (8-bit)":
            # Convert to 8-bit JPEG
            normalized = (data * 255.0).astype(np.uint8)
            img = Image.fromarray(normalized, mode='L')
            img.save(filepath, format='JPEG', quality=95)
            
        else:
            return False, f"Unknown format: {format_str}"
        
        return True, f"Exported mask to {os.path.basename(filepath)}"
        
    except Exception as e:
        return False, f"Export failed: {str(e)}"


def export_mesh(heightmap, filepath, resolution, terrain_size):
    """
    Export terrain as OBJ mesh file.
    
    Args:
        heightmap: 2D numpy array (heightmap data)
        filepath: str, output file path (.obj)
        resolution: int, mesh resolution (vertex grid size)
        terrain_size: float, physical size of terrain
    
    Returns:
        tuple: (success: bool, message: str)
    """
    try:
        # Ensure data is on CPU
        data = to_cpu(heightmap)
        
        # Resample to target resolution
        data = resample_array(data, resolution)
        
        # Generate mesh vertices and faces
        vertices = []
        faces = []
        
        # Calculate step size for terrain coordinates
        step = terrain_size / (resolution - 1)
        
        # Generate vertices
        for y in range(resolution):
            for x in range(resolution):
                # Calculate world position
                world_x = x * step - terrain_size / 2.0
                world_z = y * step - terrain_size / 2.0
                world_y = data[y, x]
                
                vertices.append((world_x, world_y, world_z))
        
        # Generate faces (two triangles per quad)
        for y in range(resolution - 1):
            for x in range(resolution - 1):
                # Vertex indices (OBJ uses 1-based indexing)
                v1 = y * resolution + x + 1
                v2 = y * resolution + (x + 1) + 1
                v3 = (y + 1) * resolution + x + 1
                v4 = (y + 1) * resolution + (x + 1) + 1
                
                # Two triangles per quad
                faces.append((v1, v2, v3))
                faces.append((v2, v4, v3))
        
        # Write OBJ file
        with open(filepath, 'w') as f:
            f.write("# Terrain mesh exported from Terrano\n")
            f.write(f"# Resolution: {resolution}x{resolution}\n")
            f.write(f"# Terrain size: {terrain_size}\n\n")
            
            # Write vertices
            for v in vertices:
                f.write(f"v {v[0]:.6f} {v[1]:.6f} {v[2]:.6f}\n")
            
            f.write("\n")
            
            # Write faces
            for face in faces:
                f.write(f"f {face[0]} {face[1]} {face[2]}\n")
        
        return True, f"Exported mesh to {os.path.basename(filepath)}"
        
    except Exception as e:
        return False, f"Mesh export failed: {str(e)}"


def get_export_filename(entity, format_str):
    """
    Generate filename for entity export.
    Uses entity name if custom, otherwise entity ID.
    
    Args:
        entity: Entity object
        format_str: str, format string like "TIFF (32-bit)"
    
    Returns:
        str: filename with extension
    """
    # Determine extension from format
    if "TIFF" in format_str:
        ext = ".tiff"
    elif "PNG" in format_str:
        ext = ".png"
    elif "JPEG" in format_str:
        ext = ".jpg"
    elif "OBJ" in format_str:
        ext = ".obj"
    else:
        ext = ".tiff"
    
    # Use entity name if custom, otherwise ID
    if hasattr(entity, '_has_custom_name') and entity._has_custom_name:
        # Sanitize filename
        filename = entity.name.replace("/", "_").replace("\\", "_")
    else:
        filename = entity.id
    
    return filename + ext


def export_roads(road_entity, output_dir, basename=None):
    """
    Export a RoadNetworkEntity's last generated network:
      <basename>_roads.json    centrelines per road: class, width, material, [x, y(height), z]
      <basename>_roadmask.png  RGB surface coverage (R = A, G = B, B = C roads)
    Returns (success, message, files).
    """
    import json
    try:
        os.makedirs(output_dir, exist_ok=True)
        if basename is None:
            basename = road_entity.name if road_entity._has_custom_name else road_entity.id
        basename = basename.replace("/", "_").replace("\\", "_")
        classes = road_entity.class_params()
        data = road_entity.network.to_dict(size=road_entity.terrain_size)
        for road, r in zip(data["roads"], road_entity.network.roads):
            from src.core.roads import road_params
            p = road_params(r, classes)
            road["width"] = p.width
            road["shoulder"] = p.shoulder
            road["decal_material"] = p.decal_material
            road["lanes"] = p.lanes
        json_path = os.path.join(output_dir, f"{basename}_roads.json")
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
        files = [json_path]
        masks = road_entity.road_masks
        if masks:
            zero = np.zeros_like(next(iter(masks.values())))
            # R = A+ and A roads, G = B, B = C
            rgb = np.dstack([np.maximum(masks.get("A+", zero), masks.get("A", zero)), masks.get("B", zero),
                             masks.get("C", zero)])
            png_path = os.path.join(output_dir, f"{basename}_roadmask.png")
            Image.fromarray(rgb.astype(np.uint8), mode="RGB").save(png_path)
            files.append(png_path)
        return True, f"Exported {len(data['roads'])} roads", files
    except Exception as e:
        return False, f"Road export failed: {e}", []


def export_foliage(foliage_entity, output_dir, heightmap=None, basename=None):
    """
    Export a FoliageEntity's last placement:
      <basename>_foliage.json          per tier: item types and columns x, y (height), z, yaw, scale, type
      <basename>_foliage_density.png   RGBA relative density (R canopy, G small trees, B shrubs, A clutter)
      <basename>_rocks_density.png     greyscale relative density of the Rocks tier
    heightmap: final heightmap (CPU) for instance heights; omitted -> no "y" column.
    Returns (success, message, files).
    """
    import json
    from src.core.foliage import bilinear_heights
    try:
        os.makedirs(output_dir, exist_ok=True)
        if basename is None:
            basename = foliage_entity.name if foliage_entity._has_custom_name else foliage_entity.id
        basename = basename.replace("/", "_").replace("\\", "_")
        fol, size = foliage_entity.foliage, foliage_entity.terrain_size
        heights_fn = None
        if heightmap is not None:
            hm = np.asarray(to_cpu(heightmap), dtype=np.float32)
            heights_fn = lambda xz: bilinear_heights(hm, xz, size)
        data = fol.to_dict(foliage_entity.tier_params(), heights_fn, size)
        json_path = os.path.join(output_dir, f"{basename}_foliage.json")
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(data, f, separators=(",", ":"))
        files = [json_path]
        if fol.density:
            shape = next(iter(fol.density.values())).shape
            to8 = lambda a: np.clip(a * 255.0 + 0.5, 0, 255).astype(np.uint8)  # noqa: E731
            rgba = np.dstack([fol.density.get(t, np.zeros(shape, np.float32))
                              for t in ("Canopy", "Small Trees", "Shrubs", "Clutter")])
            png_path = os.path.join(output_dir, f"{basename}_foliage_density.png")
            Image.fromarray(to8(rgba), mode="RGBA").save(png_path)
            files.append(png_path)
            if "Rocks" in fol.density:
                png_path = os.path.join(output_dir, f"{basename}_rocks_density.png")
                Image.fromarray(to8(fol.density["Rocks"]), mode="L").save(png_path)
                files.append(png_path)
        return True, f"Exported {fol.count():,} foliage instances", files
    except Exception as e:
        return False, f"Foliage export failed: {e}", []


def export_ground_cover(entity, output_dir, basename=None):
    """
    Export a GroundCoverEntity's last painting:
      <basename>_groundcover.png          8-bit layer index per pixel (255 = unpainted)
      <basename>_groundcover_preview.png  RGB preview colours
      <basename>_groundcover.json         legend: index -> layer, material, colour
    Returns (success, message, files).
    """
    import json
    from src.core.ground_cover import preview_rgb
    try:
        if entity.index_map is None:
            return False, "Ground cover has not been generated yet", []
        os.makedirs(output_dir, exist_ok=True)
        if basename is None:
            basename = entity.name if entity._has_custom_name else entity.id
        basename = basename.replace("/", "_").replace("\\", "_")
        idx = entity.index_map
        files = []
        p = os.path.join(output_dir, f"{basename}_groundcover.png")
        Image.fromarray(idx, mode="L").save(p)
        files.append(p)
        rgb = preview_rgb(idx, entity.layer_colors(), max_resolution=idx.shape[0])
        p = os.path.join(output_dir, f"{basename}_groundcover_preview.png")
        Image.fromarray(np.clip(rgb * 255.0 + 0.5, 0, 255).astype(np.uint8), mode="RGB").save(p)
        files.append(p)
        counts = np.bincount(idx.ravel(), minlength=256)
        legend = {"terrain_size": entity.terrain_size, "unpainted": 255, "layers": []}
        for i, layer in enumerate(entity.layer_params()):
            legend["layers"].append({"index": i, "layer": layer.name, "material": layer.material,
                                     "enabled": layer.enabled, "color": layer.color,
                                     "coverage": round(float(counts[i]) / idx.size, 4)})
        p = os.path.join(output_dir, f"{basename}_groundcover.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(legend, f, indent=1)
        files.append(p)
        return True, "Exported ground cover", files
    except Exception as e:
        return False, f"Ground cover export failed: {e}", []


def _basename(entity, basename):
    if basename is None:
        basename = entity.name if entity._has_custom_name else entity.id
    return basename.replace("/", "_").replace("\\", "_")


def export_water(entity, output_dir, basename=None):
    """
    Export a WaterEntity's last result:
      <basename>_water.json   rivers (x, surface, z points with width/depth), lakes/swamps
                              (level, area, water blocks) and the sea level
      <basename>_water.png    8-bit wet mask (255 = water)
    Returns (success, message, files).
    """
    import json
    try:
        ws = entity.water
        if ws.level_map is None:
            return False, "Water has not been generated yet", []
        os.makedirs(output_dir, exist_ok=True)
        basename = _basename(entity, basename)
        files = []
        p = os.path.join(output_dir, f"{basename}_water.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(ws.to_dict(), f, separators=(",", ":"))
        files.append(p)
        p = os.path.join(output_dir, f"{basename}_water.png")
        Image.fromarray((ws.wet_map.astype(np.uint8) * 255), mode="L").save(p)
        files.append(p)
        return True, (f"Exported {len(ws.rivers)} rivers and {len(ws.bodies)} lakes/swamps"
                      + (f", sea at {ws.sea_level:g} m" if ws.sea_level is not None else "")), files
    except Exception as e:
        return False, f"Water export failed: {e}", []


def export_roadside(entity, output_dir, heightmap=None, basename=None):
    """
    Export a RoadsideEntity's placement as <basename>_roadside.json: per category the object
    names per slot and columns x, y (height; road height for guardrails), z, yaw, pitch, slot.
    """
    import json
    from src.core.foliage import bilinear_heights
    try:
        os.makedirs(output_dir, exist_ok=True)
        basename = _basename(entity, basename)
        size = entity.terrain_size
        hm = None if heightmap is None else np.asarray(to_cpu(heightmap), dtype=np.float32)
        out = {"terrain_size": size, "categories": {}}
        total = 0
        for cat, items in entity.roadside.categories.items():
            objects, scale, yaw_off, h_off = entity.export_settings(cat)
            y = np.array(items.z, dtype=np.float64)
            ground = np.isnan(y)
            if ground.any() and hm is not None:
                y[ground] = bilinear_heights(hm, items.xz[ground], size)
            out["categories"][cat] = {
                "objects": objects, "scale": scale,
                "x": np.round(items.xz[:, 0], 3).tolist(), "y": [None if np.isnan(v) else round(float(v + h_off), 3)
                                                                 for v in y],
                "z": np.round(items.xz[:, 1], 3).tolist(),
                "yaw": np.round(items.yaw + yaw_off, 5).tolist(), "pitch": np.round(items.pitch, 5).tolist(),
                "slot": items.variant.astype(int).tolist(),
            }
            total += len(items)
        p = os.path.join(output_dir, f"{basename}_roadside.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(out, f, separators=(",", ":"))
        return True, f"Exported {total:,} roadside objects", [p]
    except Exception as e:
        return False, f"Roadside export failed: {e}", []


def export_all(root_entity, render_data, output_folder, progress_callback=None):
    """
    Batch export all terrain and mask entities.
    
    Args:
        root_entity: Root terrain entity
        render_data: TerrainData object with current heightmap
        output_folder: str, output directory path
        progress_callback: callable(entity_name, current, total), optional
    
    Returns:
        tuple: (success: bool, message: str, exported_files: list)
    """
    try:
        # Create output folder if it doesn't exist
        if not os.path.exists(output_folder):
            os.makedirs(output_folder)
        
        # Collect all exportable entities
        exportable = []
        
        def collect_entities(entity):
            if entity.entity_type == EntityType.ROOT:
                # Export terrain heightmap
                exportable.append(('terrain', entity))
            elif entity.entity_type == EntityType.MASK:
                # Export mask
                exportable.append(('mask', entity))
            elif entity.entity_type == EntityType.ROAD:
                exportable.append(('roads', entity))
            elif entity.entity_type == EntityType.FOLIAGE:
                exportable.append(('foliage', entity))
            elif entity.entity_type == EntityType.GROUND_COVER:
                exportable.append(('ground', entity))
            elif entity.entity_type == EntityType.WATER:
                exportable.append(('water', entity))
            elif entity.entity_type == EntityType.ROADSIDE:
                exportable.append(('roadside', entity))
            
            # Recurse
            for child in entity.get_children():
                collect_entities(child)
        
        collect_entities(root_entity)
        
        if not exportable:
            return False, "No exportable entities found", []
        
        # Export each entity
        exported_files = []
        total = len(exportable)
        
        for idx, (entity_type, entity) in enumerate(exportable):
            if entity_type == 'roads':
                if progress_callback:
                    progress_callback(entity.name, idx + 1, total)
                success, msg, files = export_roads(entity, output_folder)
                if success:
                    exported_files += files
                continue
            if entity_type == 'ground':
                if progress_callback:
                    progress_callback(entity.name, idx + 1, total)
                success, msg, files = export_ground_cover(entity, output_folder)
                if success:
                    exported_files += files
                continue
            if entity_type in ('water', 'roadside'):
                if progress_callback:
                    progress_callback(entity.name, idx + 1, total)
                if entity_type == 'water':
                    success, msg, files = export_water(entity, output_folder)
                else:
                    hm = render_data.heightmap if render_data is not None else None
                    success, msg, files = export_roadside(entity, output_folder, hm)
                if success:
                    exported_files += files
                continue
            if entity_type == 'foliage':
                if progress_callback:
                    progress_callback(entity.name, idx + 1, total)
                hm = render_data.heightmap if render_data is not None else None
                success, msg, files = export_foliage(entity, output_folder, hm)
                if success:
                    exported_files += files
                continue
            
            # Get export settings from entity
            resolution = int(entity.get_property("Export Resolution"))
            format_str = entity.get_property("Export Format")
            filename = entity.get_property("Export Filename").strip()
            export_dir = entity.get_property("Export Directory").strip()
            
            # Use entity ID/name if no filename
            if not filename:
                if hasattr(entity, '_has_custom_name') and entity._has_custom_name:
                    filename = entity.name
                else:
                    filename = entity.id
            
            # Add extension based on format
            if "TIFF" in format_str:
                ext = ".tiff"
            elif "PNG" in format_str:
                ext = ".png"
            elif "JPEG" in format_str:
                ext = ".jpg"
            elif "OBJ" in format_str:
                ext = ".obj"
            else:
                ext = ".tiff"
            
            if not filename.endswith(ext):
                filename += ext
            
            # Build full path
            if export_dir:
                # Use entity's export directory (relative to output folder)
                full_output_dir = os.path.join(output_folder, export_dir)
                if not os.path.exists(full_output_dir):
                    os.makedirs(full_output_dir)
                filepath = os.path.join(full_output_dir, filename)
            else:
                filepath = os.path.join(output_folder, filename)
            
            # Progress callback
            if progress_callback:
                entity_name = entity.name if hasattr(entity, 'name') else str(entity.id)
                progress_callback(entity_name, idx + 1, total)
            
            # Export
            if entity_type == 'terrain':
                if "OBJ" in format_str:
                    # Export as mesh
                    terrain_size = entity.get_property("Size")
                    success, msg = export_mesh(render_data.heightmap, filepath, resolution, terrain_size)
                else:
                    # Export as heightmap
                    success, msg = export_heightmap(render_data.heightmap, filepath, resolution, format_str)
            else:  # mask
                # Generate mask
                res = int(root_entity.get_property("Resolution"))
                size = root_entity.get_property("Size")
                
                if hasattr(render_data, 'heightmap') and render_data.heightmap is not None:
                    heightmap = render_data.heightmap
                    mask = entity.generate_mask(heightmap, size)
                else:
                    mask = entity.generate_mask((res, res), size)
                
                success, msg = export_mask(mask, filepath, resolution, format_str)
            
            if success:
                exported_files.append(filepath)
        
        summary = f"Exported {len(exported_files)} file(s) to {output_folder}"
        return True, summary, exported_files
        
    except Exception as e:
        return False, f"Batch export failed: {str(e)}", []
