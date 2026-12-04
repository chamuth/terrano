"""
Terrano's icon set: hand-drawn SVG line icons (24x24 grid, 1.75 stroke, round caps and joins),
rendered with QtSvg in any colour.

    icon("save")                    themed action icon (normal / disabled / selected states)
    node_icon(entity)               node-type glyph in the type's accent colour, with a status dot
    node_icon_for_type(EntityType)  the same without status

Use these everywhere instead of image files or painted pixmaps, so the UI keeps one style.
"""
import os

from PyQt6.QtCore import Qt, QByteArray, QRectF
from PyQt6.QtGui import QIcon, QPixmap, QPainter, QColor, QImage
from PyQt6.QtSvg import QSvgRenderer

NORMAL = "#d0d0d0"
DISABLED = "#666666"
SELECTED = "#ffffff"
SIZES = (16, 20, 24, 32, 48)

# SVG bodies drawn in currentColor
GLYPHS = {
    # --- node types ---
    "terrain": '<path d="M3 6l6-2 6 2 6-2v14l-6 2-6-2-6 2z"/><path d="M9 4v14M15 6v14"/>',
    "generator": '<path d="M2.5 20l6.5-11 4 6 3-4 5.5 9z"/><path d="M18 2.5v4M16 4.5h4"/>',
    "filter": '<path d="M3 4h18l-7 8.5V19l-4 2v-8.5z"/>',
    "mask": '<rect x="3" y="3" width="12" height="12" rx="2"/>'
            '<path d="M9 15v4a2 2 0 0 0 2 2h8a2 2 0 0 0 2-2v-8a2 2 0 0 0-2-2h-4"/>',
    "road": '<path d="M8.5 3L4 21"/><path d="M15.5 3L20 21"/><path d="M12 4v2.5M12 10.5v3M12 17.5v3"/>',
    "water": '<path d="M12 3c3.5 4.5 6 7.6 6 11a6 6 0 0 1-12 0c0-3.4 2.5-6.5 6-11z"/>'
             '<path d="M9 14.5a3 3 0 0 0 3 3"/>',
    "foliage": '<path d="M12 2.5L7 9.5h3l-4.5 6.5h13L14 9.5h3z"/><path d="M12 16v5.5"/>',
    "ground_cover": '<path d="M3 20.5h18"/><path d="M6.5 20.5c0-3.5-.8-6.2-3-8.5"/><path d="M12 20.5V10"/>'
                    '<path d="M12 14c0-3.3 2.2-5.5 5.5-5.5 0 3.3-2.2 5.5-5.5 5.5z"/><path d="M17 20.5c0-2.6 1.2-4.6 3.5-5.8"/>',
    "roadside": '<path d="M12 2.5L4.5 15h15z"/><path d="M12 15v6.5"/><path d="M8 21.5h8"/>'
                '<path d="M12 7.5v3M12 12.5h.01"/>',
    "settlement": '<path d="M2.5 21h19"/><path d="M4 21v-8l5-4.5 5 4.5v8"/><path d="M14 13.5l3.5-3 3.5 3V21"/>'
                  '<path d="M7.5 21v-4h3v4"/>',
    "buildings": '<path d="M3 21h18"/><path d="M5 21V9l5-3v15"/><path d="M10 11h9v10"/>'
                 '<path d="M13 14h3M13 17.5h3M7.5 12v.01M7.5 15.5v.01"/>',
    "props": '<path d="M5.5 21.5V3"/><path d="M5.5 4h12l-3 4 3 4h-12"/><path d="M2.5 21.5h6"/>',
    "sound": '<path d="M4 9.5h3.5L12 5v14l-4.5-4.5H4z"/><path d="M15.5 9a4 4 0 0 1 0 6"/>'
             '<path d="M18 6.5a7.5 7.5 0 0 1 0 11"/>',
    "mute": '<path d="M4 9.5h3.5L12 5v14l-4.5-4.5H4z"/><path d="M16 9.5l5 5M21 9.5l-5 5"/>',
    # --- file ---
    "new": '<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5"/>'
           '<path d="M12 11.5v6M9 14.5h6"/>',
    "open": '<path d="M3 19V6a1 1 0 0 1 1-1h5l2 2h8a1 1 0 0 1 1 1v3"/><path d="M3 19l3-8h16l-3 8z"/>',
    "folder": '<path d="M3 6a1 1 0 0 1 1-1h5l2 2h9a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1z"/>',
    "save": '<path d="M5 3h11l5 5v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2z"/><path d="M7 3v5h8V3"/>'
            '<path d="M7 21v-7h10v7"/>',
    "save_as": '<path d="M12 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v3"/><path d="M7 3v5h8V3"/>'
               '<path d="M7 21v-7h5"/><path d="M19.5 13.5a1.4 1.4 0 0 1 2 2L16 21l-2.5.5.5-2.5z"/>',
    "recent": '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    "import": '<path d="M12 3v12"/><path d="M7 10l5 5 5-5"/><path d="M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2"/>',
    "export": '<path d="M12 15V3"/><path d="M7 8l5-5 5 5"/><path d="M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2"/>',
    "package": '<path d="M21 7.5l-9-5-9 5v9l9 5 9-5z"/><path d="M3 7.5l9 5 9-5"/><path d="M12 12.5v9"/>'
               '<path d="M7.5 5l9 5"/>',
    "exit": '<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><path d="M16 17l5-5-5-5"/><path d="M21 12H9"/>',
    # --- edit ---
    "add": '<path d="M12 5v14M5 12h14"/>',
    "undo": '<path d="M9 14L4 9l5-5"/><path d="M4 9h11a5 5 0 0 1 0 10h-3"/>',
    "redo": '<path d="M15 14l5-5-5-5"/><path d="M20 9H9a5 5 0 0 0 0 10h3"/>',
    "copy": '<rect x="8" y="8" width="13" height="13" rx="2"/><path d="M16 8V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h3"/>',
    "paste": '<rect x="8" y="2" width="8" height="4" rx="1"/>'
             '<path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2"/>',
    "duplicate": '<rect x="8" y="8" width="13" height="13" rx="2"/>'
                 '<path d="M16 8V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h3"/><path d="M14.5 11.5v6M11.5 14.5h6"/>',
    "rename": '<path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"/><path d="M14 6l3 3"/>',
    "delete": '<path d="M3 6h18"/><path d="M8 6V4a1 1 0 0 1 1-1h6a1 1 0 0 1 1 1v2"/>'
              '<path d="M5 6l1 14a1 1 0 0 0 1 1h10a1 1 0 0 0 1-1l1-14"/><path d="M10 11v6M14 11v6"/>',
    "reset": '<path d="M3 12a9 9 0 1 0 2.6-6.4L3 8"/><path d="M3 3v5h5"/>',
    "eye": '<path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
    "eye_off": '<path d="M3 3l18 18"/><path d="M10.6 5.1A10 10 0 0 1 12 5c6.5 0 10 7 10 7a17 17 0 0 1-3 3.8"/>'
               '<path d="M6.6 6.6A17 17 0 0 0 2 12s3.5 7 10 7a9.7 9.7 0 0 0 5.4-1.6"/><path d="M9.9 9.9a3 3 0 0 0 4.2 4.2"/>',
    "up": '<path d="M12 19V5"/><path d="M5 12l7-7 7 7"/>',
    "down": '<path d="M12 5v14"/><path d="M19 12l-7 7-7-7"/>',
    # --- view / window / help ---
    "fit": '<path d="M3 8V5a2 2 0 0 1 2-2h3M16 3h3a2 2 0 0 1 2 2v3M21 16v3a2 2 0 0 1-2 2h-3M8 21H5a2 2 0 0 1-2-2v-3"/>'
           '<rect x="8" y="8" width="8" height="8" rx="1"/>',
    "layout": '<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M3 9h18M9 9v12"/>',
    "history": '<path d="M3 12a9 9 0 1 0 2.6-6.4L3 8"/><path d="M3 3v5h5"/><path d="M12 7.5v4.5l3 2"/>',
    "keyboard": '<rect x="2" y="6" width="20" height="12" rx="2"/>'
                '<path d="M6 10h.01M10 10h.01M14 10h.01M18 10h.01M7.5 14h9"/>',
    "help": '<circle cx="12" cy="12" r="9"/><path d="M9.5 9.2a2.5 2.5 0 0 1 4.9.6c0 1.7-2.4 2.3-2.4 3.7"/>'
            '<path d="M12 17h.01"/>',
    "info": '<circle cx="12" cy="12" r="9"/><path d="M12 11v6"/><path d="M12 7.5h.01"/>',
    "viewport_3d": '<path d="M12 2.5l8.5 4.75v9.5L12 21.5l-8.5-4.75v-9.5z"/><path d="M3.5 7.25L12 12l8.5-4.75"/>'
                   '<path d="M12 12v9.5"/>',
    "viewport_2d": '<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M3 15l5-5 4 4 3-3 6 6"/>',
    "properties": '<path d="M4 6h9M17 6h3M4 12h3M11 12h9M4 18h11M19 18h1"/>'
                  '<circle cx="15" cy="6" r="2"/><circle cx="9" cy="12" r="2"/><circle cx="17" cy="18" r="2"/>',
    "hierarchy": '<rect x="3" y="3" width="7" height="5" rx="1"/><rect x="14" y="10" width="7" height="5" rx="1"/>'
                 '<rect x="14" y="17" width="7" height="5" rx="1"/><path d="M6.5 8v11.5H14M6.5 12.5H14"/>',
    # --- panels and controls ---
    "search": '<circle cx="11" cy="11" r="7"/><path d="M20 20l-4-4"/>',
    "close": '<path d="M6 6l12 12M18 6L6 18"/>',
    "refresh": '<path d="M21 12a9 9 0 0 1-15.4 6.4L3 16"/><path d="M3 12a9 9 0 0 1 15.4-6.4L21 8"/>'
               '<path d="M21 3v5h-5"/><path d="M3 21v-5h5"/>',
    "settings": '<circle cx="12" cy="12" r="3"/><circle cx="12" cy="12" r="6.5"/>'
                '<path d="M12 2.5v3M12 18.5v3M2.5 12h3M18.5 12h3M5.3 5.3l2.1 2.1M16.6 16.6l2.1 2.1'
                'M5.3 18.7l2.1-2.1M16.6 7.4l2.1-2.1"/>',
    "brush": '<path d="M18.4 2.6a2 2 0 0 1 2.9 2.9L12 14.8 9.2 12z"/>'
             '<path d="M9 13.5c-2 0-3.5 1.5-3.5 3.5 0 1.5-1 2.5-2.5 3 3.5 1 8 0 8.5-3.5"/>',
    "stop": '<rect x="6" y="6" width="12" height="12" rx="1.5"/>',
    "edit_road": '<path d="M3 21c3-6 6-3 9-9"/><path d="M15.5 4.5a2.1 2.1 0 0 1 3 3L12 14l-3.5 1 1-3.5z"/>',
    "destination": '<path d="M12 21s-7-6.2-7-11a7 7 0 0 1 14 0c0 4.8-7 11-7 11z"/><circle cx="12" cy="10" r="2.5"/>',
    "select": '<path d="M5 3l14 7-6 2-2.5 7z"/><path d="M13 12l5.5 5.5"/>',
    "finish": '<path d="M5 21V4"/><path d="M5 4h11l-2 4 2 4H5"/>',
    "preset": '<path d="M6 3h12a1 1 0 0 1 1 1v17l-7-4-7 4V4a1 1 0 0 1 1-1z"/>',
    "image": '<rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="9" cy="9" r="2"/><path d="M21 15l-5-5L5 21"/>',
    "library": '<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/>'
               '<rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/>',
    "chevron_right": '<path d="M9 6l6 6-6 6"/>',
    "chevron_down": '<path d="M6 9l6 6 6-6"/>',
    "collapse_all": '<path d="M7 20l5-5 5 5"/><path d="M7 4l5 5 5-5"/>',
    "expand_all": '<path d="M7 15l5 5 5-5"/><path d="M7 9l5-5 5 5"/>',
    "warning": '<path d="M12 3L2 20h20z"/><path d="M12 10v4"/><path d="M12 17h.01"/>',
    "error": '<circle cx="12" cy="12" r="9"/><path d="M15 9l-6 6M9 9l6 6"/>',
    "check": '<path d="M4 12.5l5 5L20 6.5"/>',
    "other": '<circle cx="5" cy="12" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/>',
}
GLYPHS["real"] = '<circle cx="17" cy="6.5" r="2.5"/><path d="M2 20l6-9 4 5 3-3 7 7z"/>'
GLYPHS["fly"] = '<path d="M3 11l18-8-8 18-2-8z"/>'
GLYPHS["match_view"] = ('<path d="M3 8V4h4"/><path d="M17 4h4v4"/><path d="M21 16v4h-4"/><path d="M7 20H3v-4"/>'
                        '<circle cx="12" cy="12" r="3"/>')
GLYPHS["eye_height"] = '<circle cx="12" cy="5" r="2.5"/><path d="M12 8v7M8.5 21l3.5-6 3.5 6M7 11h10"/>'
GLYPHS["camera"] = ('<path d="M3 8h4l2-3h6l2 3h4v11H3z"/><circle cx="12" cy="13" r="3.5"/>')
GLYPHS["spawn"] = ('<path d="M12 3v11"/><path d="M12 4h7l-2 3 2 3h-7"/><ellipse cx="12" cy="18" rx="7" ry="2.5"/>')
GLYPHS["overlay_road"] = GLYPHS["road"]
GLYPHS["overlay_foliage"] = GLYPHS["foliage"]
GLYPHS["overlay_water"] = GLYPHS["water"]
GLYPHS["overlay_roadside"] = GLYPHS["roadside"]
# Tree editor generators and tools
GLYPHS["tree_root"] = '<path d="M12 21V11M12 14l-4-3M12 12l4-4"/><path d="M5 21h14"/>'
GLYPHS["branch"] = '<path d="M6 21C6 14 9 9 18 4"/><path d="M8.5 13.5L4 11M11 9.5l1-5"/>'
GLYPHS["leaf"] = '<path d="M5 19C5 10 10 5 20 4c-1 10-6 15-15 15z"/><path d="M5 19l8-8"/>'
GLYPHS["frond"] = '<path d="M5 20c3-7 7-12 15-16"/><path d="M8 15l-3-4M8 15l5 1M11 11L9 6M11 11l5 0M14 8l-1-4M14 8h5"/>'
GLYPHS["cap"] = '<path d="M7 20v-9a5 5 0 0 1 10 0v9"/><path d="M7 15h10"/>'
GLYPHS["knot"] = '<path d="M9 3v18M15 3v18"/><ellipse cx="12" cy="12" rx="5" ry="3.5"/>'
GLYPHS["roots"] = '<path d="M12 3v9"/><path d="M12 12c-1 3-4 5-8 6M12 12c1 3 4 5 8 6M12 12v8"/><path d="M3 13h18"/>'
GLYPHS["fruit"] = '<path d="M12 3v4"/><circle cx="12" cy="14" r="6.5"/><path d="M12 7c2-2 4-2 6-1"/>'
GLYPHS["force"] = '<path d="M3 12h15M13 6l6 6-6 6"/><path d="M3 6h6M3 18h6"/>'
GLYPHS["curve"] = '<path d="M3 20h18M4 3v17"/><path d="M4 18c5 0 6-12 10-12s4 6 6 6"/>'
GLYPHS["dice"] = ('<rect x="4" y="4" width="16" height="16" rx="3"/><circle cx="9" cy="9" r="1"/>'
                  '<circle cx="15" cy="15" r="1"/><circle cx="15" cy="9" r="1"/><circle cx="9" cy="15" r="1"/>')

# EntityType name -> (glyph, accent colour, label)
NODE_STYLES = {
    "ROOT": ("terrain", "#9fb3c8", "Terrain"),
    "GENERATOR": ("generator", "#f0b429", "Generator"),
    "FILTER": ("filter", "#b48ef0", "Filter"),
    "MASK": ("mask", "#f07fb4", "Mask"),
    "ROAD": ("road", "#f08c3c", "Road Network"),
    "WATER": ("water", "#4aa8f0", "Water"),
    "FOLIAGE": ("foliage", "#5cc46a", "Foliage"),
    "GROUND_COVER": ("ground_cover", "#a8d45a", "Ground Cover"),
    "ROADSIDE": ("roadside", "#e8d44a", "Roadside"),
    "SETTLEMENT": ("settlement", "#e07a5f", "Settlement"),
    "BUILDINGS": ("buildings", "#c9a27e", "Buildings"),
    "PROPS": ("props", "#5fd0c0", "Props"),
    "AMBIENCE": ("sound", "#7fa8e0", "Ambience"),
}
STATUS_COLORS = {"dirty": "#f0b429"}

_renderers = {}
_icons = {}


def _svg(body, color):
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="%s" '
            'stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round">%s</svg>') % (color, body)


def _renderer(name, color):
    key = (name, color)
    r = _renderers.get(key)
    if r is None:
        body = GLYPHS.get(name)
        if body is None:
            raise KeyError(f"unknown icon {name!r}")
        r = QSvgRenderer(QByteArray(_svg(body, color).encode("utf-8")))
        _renderers[key] = r
    return r


def pixmap(name, size=24, color=NORMAL, dpr=1.0):
    """The glyph rendered at `size` logical pixels."""
    renderer = _renderer(name, color)   # raises KeyError before any painting starts
    px = max(1, int(round(size * dpr)))
    img = QImage(px, px, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    try:
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        renderer.render(p, QRectF(0, 0, px, px))
    finally:
        p.end()
    pm = QPixmap.fromImage(img)
    pm.setDevicePixelRatio(dpr)
    return pm


def _dpr():
    from PyQt6.QtGui import QGuiApplication
    app = QGuiApplication.instance()
    screen = app.primaryScreen() if app is not None else None
    return max(1.0, screen.devicePixelRatio()) if screen is not None else 1.0


def _build(name, color, disabled=DISABLED, selected=SELECTED, badge=None):
    ic = QIcon()
    dpr = _dpr()
    for s in SIZES:
        ic.addPixmap(_badged(pixmap(name, s, color, dpr), badge), QIcon.Mode.Normal)
        ic.addPixmap(_badged(pixmap(name, s, disabled, dpr), badge), QIcon.Mode.Disabled)
        ic.addPixmap(_badged(pixmap(name, s, selected, dpr), badge), QIcon.Mode.Selected)
        ic.addPixmap(_badged(pixmap(name, s, selected if color == NORMAL else color, dpr), badge),
                     QIcon.Mode.Active)
    return ic


def _badged(pm, badge):
    if not badge:
        return pm
    out = QPixmap(pm)
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    w = out.width() / out.devicePixelRatio()
    d = max(5.0, w * 0.36)
    p.setPen(QColor("#1e1e1e"))
    p.setBrush(QColor(badge))
    p.drawEllipse(QRectF(w - d - 0.5, w - d - 0.5, d, d))
    p.end()
    return out


APP_ICON = os.path.join(os.path.dirname(os.path.abspath(__file__)), "terrano.png")


def app_icon():
    """Terrano's application icon (window, taskbar, About box; packaging/build.py makes the .exe icon from it)."""
    return QIcon(APP_ICON)


def icon(name, color=None):
    """Themed QIcon for a glyph name (KeyError for unknown names)."""
    color = color or NORMAL
    if name not in GLYPHS:
        raise KeyError(f"unknown icon {name!r}")
    key = ("icon", name, color)
    ic = _icons.get(key)
    if ic is None:
        ic = _icons[key] = _build(name, color)
    return ic


def node_style(entity_type):
    name = getattr(entity_type, "name", str(entity_type))
    return NODE_STYLES.get(name, ("other", NORMAL, name.title()))


def node_icon_for_type(entity_type, status=None):
    glyph, color, _label = node_style(entity_type)
    key = ("node", glyph, color, status)
    ic = _icons.get(key)
    if ic is None:
        if status == "disabled":
            ic = _build(glyph, DISABLED, DISABLED, DISABLED)
        else:
            ic = _build(glyph, color, selected=color, badge=STATUS_COLORS.get(status))
        _icons[key] = ic
    return ic


def node_status(entity):
    if not entity.get_property("Enabled"):
        return "disabled"
    return "dirty" if getattr(entity, "is_dirty", False) else None


def node_icon(entity):
    """The node's type icon with its status: greyed when disabled, an amber dot while out of date."""
    return node_icon_for_type(entity.entity_type, node_status(entity))


def node_label(entity_or_type):
    t = getattr(entity_or_type, "entity_type", entity_or_type)
    return node_style(t)[2]


def node_description(entity):
    """'Generator · Perlin Noise' style subtitle (the Type property when there is one)."""
    label = node_label(entity)
    kind = entity.properties.get("Type", {}).get("value") if "Type" in entity.properties else None
    return f"{label} · {kind}" if kind else label
