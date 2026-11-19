"""
Real preview: the level as BeamNG renders it (terrain materials, road decals, bridges, models,
water, grass, sky), built from the exporter's own objects so the preview matches the export.

Everything here works in BeamNG's frame: x east, y north, z up, origin at the terrain corner
(beam_x = x + size/2, beam_y = z + size/2 of the editor's world). The editor's VisPy view (y up,
x/z ground) is the mirror image of that frame, so models, signs and markings only read correctly
here. Modules other than render.py are free of GL and Qt.
"""
