"""
The asset library the editor is using (set by the UI's AssetService after each scan), for pipeline code
that needs model sizes while processing (lot footprints of prefabs and shapes). Qt-free; None when no
library is loaded (tests, scripts), and `generation` changes with every scan so caches can key on it.
"""
_catalog = None
generation = 0


def set_catalog(catalog):
    global _catalog, generation
    _catalog = catalog
    generation += 1


def get_catalog():
    return _catalog
