from PyQt6.QtCore import QThread, pyqtSignal


class TerrainWorker(QThread):
    """Background worker thread for terrain generation.

    Only one should run at a time (see EditorWindow.reprocess_terrain): workers share the
    entity tree and its caches. stop() makes the run abort at the next node boundary.
    QThread's own `finished` signal fires when the thread exits, whether or not a result
    was produced.
    """
    result_ready = pyqtSignal(object, float, float)  # (heightmap, terrain_size, elapsed_time)

    def __init__(self, terrain_entity, parent=None):
        super().__init__(parent)
        self.terrain_entity = terrain_entity
        self.should_stop = False

    def run(self):
        """Generate terrain in background thread"""
        from src.core.backend import to_cpu, xp
        from src.core.scene import ProcessCancelled
        import time
        try:
            start_time = time.perf_counter()

            # Get terrain resolution (grid size)
            size_str = self.terrain_entity.get_property("Resolution")
            try:
                size = int(size_str) if size_str else 512
            except ValueError:
                size = 512

            # Get physical size (default 1000.0)
            phys_size = self.terrain_entity.get_property("Size")
            if phys_size is None or phys_size <= 0: phys_size = 1000.0

            initial_heightmap = xp.zeros((size, size), dtype=xp.float32)

            # Unchanged nodes are served from their in-memory caches (keyed by input version)
            heightmap, _ = self.terrain_entity.process(
                initial_heightmap, terrain_size=phys_size, input_version="ROOT",
                cancel=lambda: self.should_stop)

            # The result may be a cache entry; make sure the UI gets its own array
            heightmap_cpu = to_cpu(heightmap)
            if heightmap_cpu is heightmap:
                heightmap_cpu = heightmap_cpu.copy()

            elapsed_time = time.perf_counter() - start_time

            if not self.should_stop:
                self.result_ready.emit(heightmap_cpu, phys_size, elapsed_time)
        except ProcessCancelled:
            pass
        except Exception as e:
            print(f"Terrain generation error: {e}")
            import traceback
            traceback.print_exc()

    def stop(self):
        """Request the run to stop (takes effect at the next node boundary)"""
        self.should_stop = True
