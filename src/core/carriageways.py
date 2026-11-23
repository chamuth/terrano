"""
Divided roads (A+) as drawn: every divided road becomes its two one-way carriageways.

The layout, profiles and carving treat a divided road as one wide road along its centreline (the middle
of the median). The exporters and the preview draw it, like BeamNG's Road Architect highway profile
(shoulder | lanes | island | island | lanes | shoulder), as two one-way roads either side of the median:

- the right carriageway (right of the centreline's direction) runs forward, the left one backward, so on
  both the median is on the left of travel and the hard shoulder on the right (right-hand traffic);
- each carriageway's paved width is lanes x lane width + hard shoulder + inner shoulder; where the
  divided road narrows (a taper into an undivided road) the median closes first and the carriageways
  narrow with it;
- the AI road of a carriageway runs along the middle of its lanes, one way (Road Architect makes one
  `road_invisible` DecalRoad per run of lanes, with oneWay set when they all run one way).

`drawing_network(network, classes)` returns a RoadNetwork whose roads are the original ones, with each
divided road replaced by its carriageways (joins onto it moved to the nearer carriageway), and the class
params to draw them with.
"""
from dataclasses import replace

import numpy as np

from src.core.roads import RoadNetwork, road_params, road_widths, nearest_on_polyline


def _offset(points, offset):
    """Polyline shifted sideways by per-sample `offset` (positive = left of travel)."""
    pts = np.asarray(points, np.float64)
    if len(pts) < 2:
        return pts.copy()
    t = np.gradient(pts, axis=0)
    t /= np.maximum(np.linalg.norm(t, axis=1, keepdims=True), 1e-12)
    normal = np.column_stack([-t[:, 1], t[:, 0]])
    return pts + normal * np.reshape(np.broadcast_to(offset, (len(pts),)), (-1, 1))


def carriageway_layout(p, total_width):
    """
    Cross-section of a divided road of class params `p` at a total paved width (per sample, (N,)):
    (median width, carriageway width, inner shoulder, lane block width) arrays. At the full width they
    are the class's values; as the road narrows (a taper) the median closes first, then the
    carriageways narrow (inner shoulder first, then the lanes), down to an undivided road's lanes.
    """
    w = np.asarray(total_width, np.float64)
    full = float(p.width)
    lanes_w = p.lanes * p.lane_width
    lost = np.clip(full - w, 0.0, None)
    median = np.clip(p.median_width - lost, 0.0, None)
    cw = (w - median) / 2.0
    # Narrowing carriageways keep their lanes as long as they can: the shoulders go first
    inner = np.clip(np.minimum(p.inner_shoulder, cw - lanes_w - p.hard_shoulder), 0.25, p.inner_shoulder)
    inner = np.where(median > 0.05, inner, np.minimum(inner, 0.25))
    lane_block = np.clip(cw - inner - np.minimum(p.hard_shoulder, np.maximum(cw - inner - lanes_w, 0.25)),
                         0.5, lanes_w)
    return median, cw, inner, lane_block


def carriageways(road, p):
    """The two carriageway Roads of divided road `road` (class params `p`): (right, left), each with
    points running in its direction of travel, per-sample `widths`, and `ai_offset` / `ai_width` (the
    lane block's centre offset from the carriageway's centreline, left positive, and its width)."""
    w = road_widths(road, {road.cls: p})
    median, cw, inner, lane_block = carriageway_layout(p, w)
    off = median / 2.0 + cw / 2.0
    out = []
    for side in (-1.0, 1.0):
        pts = _offset(road.points, side * off)
        h = np.asarray(road.heights, np.float64)
        if side > 0:                     # the left carriageway runs backward
            pts, h, cw_s, inner_s, lb = pts[::-1], h[::-1], cw[::-1], inner[::-1], lane_block[::-1]
        else:
            cw_s, inner_s, lb = cw, inner, lane_block
        r = road.copy()
        r.points, r.heights = np.ascontiguousarray(pts), np.ascontiguousarray(h)
        r.widths = np.ascontiguousarray(cw_s)
        r.width = float(np.max(cw_s))
        r.kind, r.one_way = "carriageway", True
        r.lanes = int(p.lanes)
        r.join_road = r.start_join = None
        r.join_kind = r.start_kind = "T"
        r.taper_start = r.taper_end = None
        n = len(pts)
        if road.bridges and side > 0:
            r.bridges = [(n - 1 - b, n - 1 - a) for a, b in road.bridges][::-1]
        r.mud = []
        # Lane block: from the inner shoulder's edge (left of travel) towards the hard shoulder
        r.ai_offset = np.ascontiguousarray(cw_s / 2.0 - inner_s - lb / 2.0)
        r.ai_width = np.ascontiguousarray(lb)
        r.inner_shoulder = np.ascontiguousarray(inner_s)
        r.lane_block = np.ascontiguousarray(lb)
        r.edge_sides = (-1, 1) if p.median_width >= 6.0 else (-1,)    # verge blends; a paved median has none
        r.divided_parent = None
        out.append(r)
    return out


def drawing_network(network, classes):
    """(network, classes) with every divided road replaced by its two carriageways (see module doc).
    Networks without divided roads come back as they are."""
    divided = {i for i, r in enumerate(network.roads)
               if r.cls in classes and getattr(classes[r.cls], "divided", False) and r.heights is not None
               and len(r.points) >= 2}
    if not divided:
        return network, classes
    roads, index = [], {}
    for i, r in enumerate(network.roads):
        if i in divided:
            pair = carriageways(r, road_params(r, classes))
            index[i] = []
            for c, tag in zip(pair, "RL"):
                c.divided_parent = i
                c.name_key = f"{i}{tag}"      # names in the export: the original index + R / L
                index[i].append(len(roads))
                roads.append(c)
        else:
            index[i] = [len(roads)]
            c = r.copy()
            c.name_key = str(i)
            roads.append(c)

    def remap(j, q):
        """Index in the drawn network of road j, for a join at point q (the nearer carriageway)."""
        if j is None or j not in index:
            return None
        cands = index[j]
        if len(cands) == 1:
            return cands[0]
        d = [np.linalg.norm(nearest_on_polyline(roads[k].points, q)[0] - q) for k in cands]
        return cands[int(np.argmin(d))]

    for i, r in enumerate(network.roads):
        if i in divided:
            continue
        k = index[i][0]
        for attr, kind_attr, q in (("join_road", "join_kind", r.points[-1]), ("start_join", "start_kind", r.points[0])):
            j = getattr(r, attr)
            if j in divided and getattr(r, kind_attr) == "continue":
                # A road carrying on from a divided road's end: both carriageways meet its end there (the
                # forward one runs into it or out of it, the backward one the other way)
                setattr(roads[k], attr, None)
                par = network.roads[j]
                at_start = np.hypot(*(par.points[0] - q)) <= np.hypot(*(par.points[-1] - q))
                right, left = (roads[c] for c in index[j])
                # right runs start -> end of the divided road, left end -> start
                into = left if at_start else right          # traffic leaving the highway into road k
                out_of = right if at_start else left         # traffic joining the highway from road k
                into.join_road, into.join_kind = k, "continue"
                out_of.start_join, out_of.start_kind = k, "continue"
                continue
            setattr(roads[k], attr, remap(j, q))
    # Draw the carriageways with their own width
    out_classes = dict(classes)
    for c, p in classes.items():
        if getattr(p, "divided", False):
            out_classes[c] = replace(p, width=float(p.carriageway_width), centre_line="None")
    return RoadNetwork(roads=roads, destinations=list(network.destinations),
                       junctions=list(network.junctions)), out_classes
