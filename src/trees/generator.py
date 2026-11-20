"""
Tree generation entry points. A tree is a document of generators (graph.py), grown by grow.py and
meshed by mesh.py into a TreeModel that dae.py writes like the stock BeamNG trees.

`build(species, params, seed)` grows a species template with format-1 parameters (kept for scripts and
older callers); `build_model(doc, seed)` grows any document.
"""
from src.trees.mesh import BILLBOARD_PX, MeshData, TreeModel, build_model, detail_sizes      # noqa: F401
from src.trees.materials import tint                                                         # noqa: F401
from src.trees.templates import (CROWN_SHAPES, V1_PARAMS as PARAMS, V1_DEFAULTS as PARAM_DEFAULTS,  # noqa: F401
                                 new_document, resolve_params)

GENERATOR_VERSION = 2

WIND_PARAMS = [      # forest item fields (BeamNG's forest wind), defaults from the species
    ("windScale", 0.0, 3.0, "Overall wind response."),
    ("trunkBendScale", 0.0, 0.3, "How far the trunk bends."),
    ("branchAmp", 0.0, 1.0, "Branch sway (weighted by the blue vertex colour)."),
    ("detailAmp", 0.0, 2.0, "Leaf flutter (weighted by the red vertex colour)."),
    ("detailFreq", 0.0, 8.0, "Leaf flutter frequency."),
]


def build(species_key, params, seed):
    """TreeModel of a species template with format-1 parameters."""
    return build_model(new_document(species_key, params), seed)
