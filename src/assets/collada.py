"""
Minimal Collada (.dae) reader for previews and material dependencies.

Handles <triangles>/<polylist>/<polygons> with VERTEX/NORMAL/TEXCOORD inputs, node transforms
(<matrix>, <translate>, <rotate>, <scale>), <instance_geometry>/<instance_node> and material binding
(symbol -> material -> effect -> image). Geometry is flattened (one vertex per triangle corner).

BeamNG shapes keep several LODs and helper meshes under a `base00/start01` hierarchy; mesh nodes end
in their detail size (`rock_a400`, `rock_a200`). Only the highest-detail meshes are kept, and
collision, null-detail and billboard nodes are skipped. Other files keep all meshes.
"""
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

import numpy as np

SKIP_PREFIXES = ("colmesh", "collision", "nulldetail", "bb__", "los-", "col-", "autobillboard")
LOD_RE = re.compile(r"(\d+)$")
MAX_TRIANGLES = 400_000


@dataclass
class MeshPart:
    material: str               # Collada material name (BeamNG maps it to a Material via mapTo/name)
    image: str                  # texture path from the dae's own effect, if any (relative to the dae)
    positions: np.ndarray       # (n, 3) float32, Z up
    normals: np.ndarray         # (n, 3) float32
    uvs: np.ndarray             # (n, 2) float32 or None
    color: tuple = (0.7, 0.7, 0.7, 1.0)

    @property
    def triangles(self):
        return len(self.positions) // 3


@dataclass
class ColladaModel:
    parts: list = field(default_factory=list)
    materials: list = field(default_factory=list)     # all material names referenced by kept meshes
    lod: int = None
    up_axis: str = "Z_UP"

    @property
    def triangles(self):
        return sum(p.triangles for p in self.parts)

    def bounds(self):
        if not self.parts:
            return np.zeros(3, np.float32), np.zeros(3, np.float32)
        allp = np.concatenate([p.positions for p in self.parts])
        return allp.min(0), allp.max(0)


def _strip_ns(root):
    for el in root.iter():
        if isinstance(el.tag, str) and "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
    return root


def _floats(text):
    return np.array(text.split(), dtype=np.float32) if text and text.strip() else np.zeros(0, np.float32)


def _ints(text):
    return np.array(text.split(), dtype=np.int64) if text and text.strip() else np.zeros(0, np.int64)


def _rot(axis, deg):
    x, y, z = axis / (np.linalg.norm(axis) or 1.0)
    a = np.radians(deg)
    c, s, t = np.cos(a), np.sin(a), 1 - np.cos(a)
    m = np.eye(4)
    m[:3, :3] = [[t * x * x + c, t * x * y - s * z, t * x * z + s * y],
                 [t * x * y + s * z, t * y * y + c, t * y * z - s * x],
                 [t * x * z - s * y, t * y * z + s * x, t * z * z + c]]
    return m


def _node_matrix(node):
    m = np.eye(4)
    for ch in node:
        tag = ch.tag
        if tag == "matrix":
            v = _floats(ch.text)
            if v.size == 16:
                m = m @ v.reshape(4, 4).astype(np.float64)
        elif tag == "translate":
            v = _floats(ch.text)
            t = np.eye(4)
            t[:3, 3] = v[:3]
            m = m @ t
        elif tag == "rotate":
            v = _floats(ch.text)
            if v.size == 4:
                m = m @ _rot(v[:3].astype(np.float64), float(v[3]))
        elif tag == "scale":
            v = _floats(ch.text)
            s = np.eye(4)
            s[0, 0], s[1, 1], s[2, 2] = v[:3]
            m = m @ s
    return m


class _Doc:
    def __init__(self, root):
        self.root = root
        self.ids = {el.get("id"): el for el in root.iter() if el.get("id")}

    def ref(self, url):
        return self.ids.get((url or "").lstrip("#"))

    def source_array(self, src_el):
        """(values (n, stride), stride) for a <source>."""
        fa = src_el.find("float_array")
        acc = src_el.find("technique_common/accessor")
        stride = int(acc.get("stride", 1)) if acc is not None else 1
        vals = _floats(fa.text if fa is not None else "")
        n = vals.size // max(stride, 1)
        return vals[:n * stride].reshape(n, stride)

    def material_info(self, mat_id):
        """(name, image path, colour) for a <material> id."""
        mat = self.ids.get(mat_id)
        if mat is None:
            return mat_id, None, (0.7, 0.7, 0.7, 1.0)
        name = mat.get("name") or re.sub(r"-material$", "", mat_id)
        image, color = None, (0.7, 0.7, 0.7, 1.0)
        inst = mat.find("instance_effect")
        eff = self.ref(inst.get("url")) if inst is not None else None
        if eff is not None:
            tex = eff.find(".//diffuse/texture")
            if tex is not None:
                image = self._sampler_image(eff, tex.get("texture"))
            col = eff.find(".//diffuse/color")
            if col is not None:
                c = _floats(col.text)
                if c.size >= 3:
                    color = tuple(float(x) for x in c[:4]) + ((1.0,) if c.size == 3 else ())
        return name, image, color

    def _sampler_image(self, eff, sampler_sid):
        params = {p.get("sid"): p for p in eff.iter("newparam")}
        img_id = sampler_sid
        p = params.get(sampler_sid)
        if p is not None:
            src = p.find(".//source")
            if src is not None and src.text:
                surf = params.get(src.text.strip())
                init = surf.find(".//init_from") if surf is not None else None
                if init is not None and init.text:
                    img_id = init.text.strip()
        img = self.ids.get(img_id)
        if img is not None:
            init = img.find(".//init_from")
            if init is not None:
                ref = init.find("ref")
                text = (ref.text if ref is not None else init.text) or ""
                return text.strip().replace("file:///", "").replace("file://", "")
        return None


def _primitive_arrays(doc, mesh, prim):
    """Flattened (positions, normals, uvs) for one primitive element."""
    inputs = prim.findall("input")
    if not inputs:
        return None
    stride = max(int(i.get("offset", 0)) for i in inputs) + 1
    tag = prim.tag
    if tag == "polygons":
        polys = [_ints(p.text) for p in prim.findall("p")]
        idx = np.concatenate(polys) if polys else np.zeros(0, np.int64)
        vcount = np.array([len(p) // stride for p in polys], np.int64)
    else:
        idx = _ints(prim.findtext("p", ""))
        vcount = _ints(prim.findtext("vcount", "")) if tag == "polylist" else None
    if idx.size == 0:
        return None
    idx = idx[: idx.size // stride * stride].reshape(-1, stride)
    # Triangulate polygons as fans
    if vcount is not None and vcount.size:
        starts = np.concatenate([[0], np.cumsum(vcount)[:-1]])
        corners = []
        for s, n in zip(starts, vcount):
            for k in range(1, n - 1):
                corners += [s, s + k, s + k + 1]
        idx = idx[np.array(corners, np.int64)] if corners else idx[:0]
    else:
        idx = idx[: len(idx) // 3 * 3]

    pos = nrm = uv = None
    for inp in inputs:
        sem, off = inp.get("semantic"), int(inp.get("offset", 0))
        src = doc.ref(inp.get("source"))
        if src is None:
            continue
        if sem == "VERTEX":
            for vi in src.findall("input"):
                vsrc = doc.ref(vi.get("source"))
                if vsrc is None:
                    continue
                arr = doc.source_array(vsrc)
                if vi.get("semantic") == "POSITION":
                    pos = arr[idx[:, off] % max(len(arr), 1), :3]
                elif vi.get("semantic") == "NORMAL" and nrm is None:
                    nrm = arr[idx[:, off] % max(len(arr), 1), :3]
                elif vi.get("semantic") == "TEXCOORD" and uv is None:
                    uv = arr[idx[:, off] % max(len(arr), 1), :2]
        elif sem == "NORMAL" and nrm is None:
            arr = doc.source_array(src)
            nrm = arr[idx[:, off] % max(len(arr), 1), :3]
        elif sem == "TEXCOORD" and uv is None and inp.get("set", "0") in ("0", None):
            arr = doc.source_array(src)
            uv = arr[idx[:, off] % max(len(arr), 1), :2]
        elif sem == "TEXCOORD" and uv is None:
            arr = doc.source_array(src)
            uv = arr[idx[:, off] % max(len(arr), 1), :2]
    if pos is None or len(pos) == 0:
        return None
    return pos, nrm, uv


def _face_normals(pos):
    tri = pos.reshape(-1, 3, 3)
    n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-12)
    return np.repeat(n, 3, axis=0)


def _collect(doc, node, matrix, path, out, depth=0):
    if depth > 64:
        return
    m = matrix @ _node_matrix(node)
    name = (node.get("name") or node.get("id") or "")
    here = path + [name]
    for ig in node.findall("instance_geometry"):
        out.append((here, m, ig))
    for inode in node.findall("instance_node"):
        target = doc.ref(inode.get("url"))
        if target is not None:
            _collect(doc, target, m, here, out, depth + 1)
    for ch in node.findall("node"):
        _collect(doc, ch, m, here, out, depth + 1)


def _skipped(path):
    return any(p.lower().startswith(SKIP_PREFIXES) for p in path if p)


def _detail(path):
    m = LOD_RE.search(path[-1] if path else "")
    return int(m.group(1)) if m else None


AUTOBILLBOARD_RE = re.compile(r"^bb_+autobillboard(\d+)", re.IGNORECASE)


class _Parsed:
    """A dae read once: its document, mesh instances and units, for building any of its LODs."""

    def __init__(self, data):
        root = _strip_ns(ET.fromstring(data))
        self.doc = _Doc(root)
        self.up = (root.findtext("asset/up_axis") or "Z_UP").strip().upper()
        unit = root.find("asset/unit")
        self.meter = float(unit.get("meter", 1.0)) if unit is not None else 1.0
        scene = root.find("scene/instance_visual_scene")
        vs = self.doc.ref(scene.get("url")) if scene is not None else root.find("library_visual_scenes/visual_scene")
        instances = []
        self.billboard = None
        if vs is not None:
            for node in vs.findall("node"):
                _collect(self.doc, node, np.eye(4), [], instances)
            # BeamNG's runtime imposter: shown below this many pixels (no geometry in the file)
            for node in vs.iter("node"):
                m = AUTOBILLBOARD_RE.match(node.get("name") or node.get("id") or "")
                if m:
                    self.billboard = int(m.group(1))
                    break
        self.instances = [i for i in instances if not _skipped(i[0])]
        self.beamng = any(p.lower().startswith(("base", "start")) for i in self.instances for p in i[0][:-1])
        self.details = sorted({d for d in (_detail(i[0]) for i in self.instances) if d is not None})             if self.beamng else []

    def choose(self, lod):
        if not self.details:
            return None
        if lod == "highest":
            return self.details[-1]
        if lod == "lowest":
            return self.details[0]
        return min(self.details, key=lambda d: abs(d - int(lod)))

    def model(self, chosen_lod):
        instances = self.instances
        if chosen_lod is not None:
            instances = [i for i in instances if _detail(i[0]) in (chosen_lod, None)]
        return _build_model(self.doc, instances, self.up, self.meter, chosen_lod)


def parse_collada(data, lod="highest"):
    """Parse .dae bytes into a ColladaModel. lod: 'highest', 'lowest' or an int detail size."""
    parsed = _Parsed(data)
    return parsed.model(parsed.choose(lod))


def parse_collada_lods(data):
    """
    Every detail level of a dae: ([(detail size, ColladaModel)] highest detail first, autobillboard
    pixel size or None). A file without BeamNG detail levels gives one model with size None.
    """
    parsed = _Parsed(data)
    sizes = list(reversed(parsed.details)) or [None]
    return [(d, parsed.model(d)) for d in sizes], parsed.billboard


def _build_model(doc, instances, up, meter, chosen_lod):
    up_fix = np.eye(4)
    if up == "Y_UP":            # to Z up: (x, y, z) -> (x, -z, y)
        up_fix = np.array([[1, 0, 0, 0], [0, 0, -1, 0], [0, 1, 0, 0], [0, 0, 0, 1]], np.float64)
    elif up == "X_UP":
        up_fix = np.array([[0, -1, 0, 0], [1, 0, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]], np.float64)

    model = ColladaModel(lod=chosen_lod, up_axis=up)
    tri_budget = MAX_TRIANGLES
    mats_seen = []
    for _path, m, ig in instances:
        geom = doc.ref(ig.get("url"))
        mesh = geom.find("mesh") if geom is not None else None
        if mesh is None:
            continue
        binding = {im.get("symbol"): im.get("target", "").lstrip("#")
                   for im in ig.iter("instance_material")}
        full = up_fix @ m
        full[:3, :3] *= meter
        full[:3, 3] *= meter
        nmat = np.linalg.inv(full[:3, :3]).T if abs(np.linalg.det(full[:3, :3])) > 1e-12 else full[:3, :3]
        for prim in mesh:
            if prim.tag not in ("triangles", "polylist", "polygons"):
                continue
            arrays = _primitive_arrays(doc, mesh, prim)
            if arrays is None:
                continue
            pos, nrm, uv = arrays
            if tri_budget <= 0:
                break
            if len(pos) // 3 > tri_budget:
                pos, nrm = pos[: tri_budget * 3], (nrm[: tri_budget * 3] if nrm is not None else None)
                uv = uv[: tri_budget * 3] if uv is not None else None
            tri_budget -= len(pos) // 3
            p = (pos.astype(np.float64) @ full[:3, :3].T + full[:3, 3]).astype(np.float32)
            if nrm is not None and len(nrm) == len(pos):
                n = (nrm.astype(np.float64) @ nmat.T)
                n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-12)
                n = n.astype(np.float32)
            else:
                n = _face_normals(p).astype(np.float32)
            symbol = prim.get("material")
            mat_id = binding.get(symbol, symbol or "")
            name, image, color = doc.material_info(mat_id)
            if name not in mats_seen:
                mats_seen.append(name)
            model.parts.append(MeshPart(name, image, p, n,
                                        uv.astype(np.float32) if uv is not None and len(uv) == len(pos) else None,
                                        color))
    model.materials = mats_seen
    return model


def material_names(data):
    """
    Every material name a dae binds, in all LODs and billboard / imposter nodes (the game loads
    them all; a tree's distant LOD uses its own 'm_..._distant' material).
    """
    try:
        root = _strip_ns(ET.fromstring(data))
    except Exception:
        return []
    doc = _Doc(root)
    out = []
    for im in root.iter("instance_material"):
        target = (im.get("target") or "").lstrip("#") or im.get("symbol") or ""
        if not target:
            continue
        name = doc.material_info(target)[0]
        if name and name not in out:
            out.append(name)
    return out
