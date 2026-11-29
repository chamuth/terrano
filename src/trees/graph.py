"""
The tree document (format 2): a SpeedTree-like hierarchy of generators.

    Tree          the root: sink, detail levels, collision
      Branch      trunks, boughs, twigs, roots (skin: tube, frond ribbon or invisible spine)
        Leaf      cards cut from a leaf atlas, attached at their stem
        Cap       closes the tip of every parent node
        Fruit     mesh fruits or pods (sphere, ovoid, drupe, pear, pod) hanging from a stalk, in bunches
      Frond, Knot, Roots are Branch generators with other defaults (a ribbon; a short thick stub; roots
      running out from the trunk base along the ground)

Every generator places nodes on every node of its parent by its generation Mode. Properties come from
the schema below (`TYPES`); a generator stores only what differs from its type's defaults, each value
either a plain number/string or {"v": value, "var": random +- range, "curve": [[x, y], ...]}.

Branch skins are fused into their parents (Weld), displaced (Displacement: flutes, buttresses, roughness,
burls) and UV mapped for tiling bark (Texture), see skin.py. Individual nodes can be edited by hand
(`edits`: {node key: {pitch, yaw, bend, length, radius, deleted}}, see `node_edit`).

Document:
    {"format": 2, "name", "uid", "species", "variants", "seed", "generator": GENERATOR_VERSION,
     "generators": [{"id", "type", "name", "parent", "enabled", "seed", "props"}],
     "forces": [{"id", "type", "name", "position", "direction", "strength", "radius", "generators"}],
     "materials": {slot: {...}}, "edits": {node key: {...}}, "wind": {...}, "built": {...}}
"""
import copy
import uuid
from dataclasses import dataclass

from src.trees import curves

FORMAT = 2

MODES = ["Absolute", "Proportional", "Steps", "Phyllotaxy", "Nodes", "Interval", "Bifurcation", "Flood", "Parent",
         "Tip"]
AZIMUTHS = ["Golden", "Alternate", "Even", "Random"]
ARRANGEMENTS = ["Spiral", "Distichous", "Opposite", "Decussate", "Whorled"]
SKINS = ["Tube", "Frond", "Spine Only"]
ORIENTATIONS = ["Cluster", "Herringbone", "Upright"]
ENVELOPES = ["None", "Clip", "Fill"]
FORCE_TYPES = ["Direction", "Magnet", "Gnarl", "Curl", "Return", "Planar"]
COLLISIONS = ["Trunk", "Bark Mesh", "None"]
WELDS = ["Fused", "Floating"]
FRUIT_SHAPES = ["Sphere", "Ovoid", "Drupe", "Pear", "Pod", "Flat Pod"]


@dataclass(frozen=True)
class PropDef:
    name: str
    kind: str                   # "float" | "int" | "enum" | "bool" | "slot"
    default: object
    lo: float = None
    hi: float = None
    group: str = ""
    tip: str = ""
    options: tuple = None
    curve: str = None           # None | "parent" | "profile"
    var: bool = False           # supports a random +- range
    default_curve: tuple = None


def P(name, kind, default, lo=None, hi=None, group="", tip="", options=None, curve=None, var=False,
      default_curve=None):
    return PropDef(name, kind, default, lo, hi, group, tip, tuple(options) if options else None, curve, var,
                   tuple(tuple(p) for p in default_curve) if default_curve else None)


GENERATION = [
    P("Mode", "enum", "Absolute", group="Generation", options=MODES,
      tip="How nodes are placed on each parent node. Absolute: Count nodes. Proportional: Count on parent "
          "nodes at least 60% as long as the longest, fewer on shorter ones. Steps: whorls of Per Step nodes. "
          "Phyllotaxy: Count nodes on the golden angle. Nodes: a node every Internode metres from the tip down, "
          "arranged like real shoots (spiral, distichous, opposite, decussate, whorled). Interval: Per Node "
          "children every Interval metres. Bifurcation: children where the parent's spine kinks, carrying on "
          "its old direction (sympodial growth). Flood: Count at random spots. Parent: Count at the parent's "
          "base. Tip: Count at the parent's tip."),
    P("Count", "float", 10.0, 0, 400, "Generation", "Nodes per parent node (Absolute, Proportional, "
      "Phyllotaxy, Flood, Parent, Tip).", var=True),
    P("Steps", "int", 6, 1, 100, "Generation", "Whorls per parent node (Steps mode)."),
    P("Per Step", "int", 3, 1, 20, "Generation", "Nodes in each whorl (Steps mode)."),
    P("Interval", "float", 0.5, 0.02, 20, "Generation", "Distance between nodes (m, Interval mode)."),
    P("Arrangement", "enum", "Spiral", group="Generation", options=ARRANGEMENTS,
      tip="Nodes mode: Spiral: one child per node, each 137.5 deg on. Distichous: one per node, alternating "
          "sides in one plane (elm, beech twigs). Opposite: pairs in one plane. Decussate: pairs, each pair "
          "turned 90 deg (maple, ash). Whorled: Per Node children around each node (pines)."),
    P("Internode", "float", 0.4, 0.01, 20, "Generation", "Distance between nodes along the parent (m, Nodes "
      "mode), counted down from the Last boundary.", curve="parent"),
    P("Per Node", "int", 1, 1, 24, "Generation", "Children at each node (Interval mode, Whorled "
      "arrangement), spread evenly over Sweep."),
    P("Sweep", "float", 360.0, 10, 360, "Generation", "Share of the circle the children of one node spread "
      "over (deg): under 360 puts them on one side (Interval, Whorled, Even azimuth)."),
    P("Spiral", "float", 0.0, -180, 180, "Generation", "Extra turn from each node to the next (deg; Nodes, "
      "Interval with Per Node > 1)."),
    P("Stagger", "bool", False, group="Generation", tip="Every other node is turned by half a slot, so "
      "children of neighbouring nodes don't line up (Interval with Per Node > 1, Whorled)."),
    P("Kink Angle", "float", 25.0, 2, 120, "Generation", "Bifurcation: how sharply the parent's spine must turn "
      "for a child to grow there (deg). The parent needs kinks: give it Jink or strong Noise."),
    P("Kink Spacing %", "float", 12.0, 1, 100, "Generation", "Bifurcation: closest two children may be, and "
      "the stretch of spine each turn is measured over (% of the parent's length)."),
    P("Kink Align", "float", 0.0, 0, 1, "Generation", "Bifurcation: turns the children from the outside of "
      "each bend towards alternating left and right of the parent, in one plane."),
    P("First %", "float", 0.0, 0, 100, "Generation", "Lowest point on the parent where nodes grow."),
    P("Last %", "float", 100.0, 0, 100, "Generation", "Highest point on the parent where nodes grow."),
    P("Azimuth", "enum", "Golden", group="Generation", options=AZIMUTHS,
      tip="Direction around the parent. Golden: 137.5 deg apart. Alternate: left and right in a flat fan "
          "(twigs). Even: evenly spaced. Random."),
    P("Rotation", "float", 0.0, -180, 180, "Generation", "Turns all nodes around the parent (deg)."),
    P("Rotation Jitter", "float", 14.0, 0, 180, "Generation", "Random turn around the parent (deg)."),
    P("Position Jitter", "float", 0.6, 0, 1, "Generation", "Random shift along the parent (share of the "
      "spacing)."),
    P("Knockout %", "float", 0.0, 0, 100, "Generation", "Randomly removes this share of the nodes.",
      curve="parent"),
    P("Pruning", "float", 1.0, 0, 1, "Generation", "Removes nodes where this value (with its curve) is "
      "below 0.5: draw the curve to cut nodes out of parts of the parent.", curve="parent"),
    P("Size Scalar", "float", 1.0, 0.05, 5, "Generation", "Scales the nodes' length and radius.",
      curve="parent", var=True),
]

SPINE = [
    P("Length", "float", 1.0, 0, 80, "Spine", "Length (m).", curve="parent", var=True),
    P("Length %", "float", 0.0, 0, 200, "Spine", "Added length as % of the parent node's length.",
      curve="parent", var=True),
    P("Start Angle", "float", 50.0, -180, 180, "Spine", "Angle from the parent's direction (deg): 0 grows "
      "along the parent, 90 straight out.", curve="parent", var=True),
    P("Gravity", "float", 0.2, -2, 3, "Spine", "Pulls the spine down (negative: up), weighted by its "
      "curve along the node.", curve="profile", var=True, default_curve=[[0, 0], [1, 1]]),
    P("Rise", "float", 0.0, -1, 1, "Spine", "Bends the spine towards the sky (light seeking), weighted "
      "by its curve along the node.", curve="profile", default_curve=[[0, 1], [1, 0]]),
    P("Noise", "float", 0.2, 0, 2, "Spine", "Random wandering of the spine.", curve="profile", var=True),
    P("Noise Smoothness", "float", 0.65, 0, 0.95, "Spine", "How long the noise keeps its direction: high values "
      "wander in long sweeps, low values twitch."),
    P("Curl", "float", 0.0, -180, 180, "Spine", "Bends the spine steadily to one side (deg per metre); with Curl "
      "Twist it coils (gnarled junipers, sinuous limbs).", curve="profile", var=True),
    P("Curl Twist", "float", 0.0, -180, 180, "Spine", "Turns the curl's direction around the spine as it grows "
      "(deg per metre): S-curves and corkscrews."),
    P("Late Noise", "float", 0.0, 0, 3, "Spine", "SpeedTree's late noise: shifts the finished spine sideways "
      "by smooth noise, up to about a tenth of its length per unit, fading in over the first few base radii "
      "so the joint stays clean. Sinuous trunks and limbs that still head the same way.", curve="profile",
      var=True, default_curve=[[0, 0], [1, 1]]),
    P("Late Turbulence", "float", 0.5, 0, 4, "Spine", "Late Noise: how many waves along the node (the noise "
      "repeats every 1 / turbulence of it)."),
    P("Late Smooth", "float", 0.0, 0, 1, "Spine", "Late Noise: smooths the shifts along the node."),
    P("Early Noise", "float", 0.0, 0, 3, "Spine", "SpeedTree's early noise: random turns that build up as "
      "the spine grows and are let out in one go once they pass Early Threshold, giving straight runs and "
      "sudden kinks (what Bifurcation branches from).", curve="profile", var=True,
      default_curve=[[0, 0], [1, 1]]),
    P("Early Turbulence", "float", 0.5, 0, 4, "Spine", "Early Noise: how quickly the turning changes along "
      "the node."),
    P("Early Threshold", "float", 0.5, 0, 4, "Spine", "Early Noise: how much turning (x 45 deg) builds up "
      "before the spine kinks: low values bend smoothly, high values make few sharp kinks."),
    P("Jink", "float", 0.0, 0, 2, "Spine", "Sudden kinks every few segments."),
    P("Break Chance %", "float", 0.0, 0, 100, "Spine", "Chance the node is broken off part way."),
    P("Force Strength", "float", 1.0, 0, 5, "Spine", "How strongly the scene's forces bend this "
      "generator.", curve="profile"),
    P("Ground Hug", "float", 0.0, 0, 1, "Spine", "Holds the spine near the ground instead of letting it dive in: "
      "roots run along the surface and sink gradually, down to Ground Depth at their tips."),
    P("Ground Depth", "float", 0.5, -1, 3, "Spine", "How deep below the ground a hugging spine is by its tip (m); "
      "it starts at the surface."),
    P("Envelope", "enum", "None", group="Shape Control", options=ENVELOPES,
      tip="Shape control: Clip shortens nodes reaching outside an ellipsoid around the parent; Fill also "
          "stretches short ones out to it."),
    P("Envelope Size", "float", 4.0, 0.1, 60, "Shape Control", "Horizontal radius of the envelope (m)."),
    P("Envelope Height %", "float", 100.0, 10, 400, "Shape Control", "Vertical radius as % of the "
      "horizontal one."),
    P("Envelope Center %", "float", 60.0, 0, 100, "Shape Control", "Where the envelope's centre sits on "
      "the parent node."),
]

SKIN = [
    P("Skin", "enum", "Tube", group="Skin", options=SKINS,
      tip="Tube: bark. Frond: a ribbon with the material's whole texture along it (palms, ferns). Spine "
          "Only: invisible, only carries children."),
    P("Radius", "float", 0.0, 0, 3, "Skin", "Base radius (m).", var=True),
    P("Radius %", "float", 50.0, 0, 100, "Skin", "Added radius as % of the parent's radius where the "
      "node starts.", var=True),
    P("Radius By Length", "float", 0.8, 0, 2, "Skin", "Shorter nodes of this generator are thinner "
      "(exponent of length / longest)."),
    P("Taper", "float", 0.85, 0, 1, "Skin", "Radius lost from base to tip.", curve="profile"),
    P("Squash", "float", 1.0, 0.3, 1, "Skin", "Flattens the cross-section."),
    P("Flare", "float", 0.0, 0, 3, "Skin", "Extra radius at the base (root flare)."),
    P("Flare Height", "float", 0.45, 0.05, 5, "Skin", "How far up the flare reaches (m)."),
    P("Frond Width", "float", 0.8, 0.02, 10, "Skin", "Ribbon width (m, Frond skin).", curve="profile",
      default_curve=[[0, 0.3], [0.3, 1], [1, 0.25]]),
    P("Frond Fold", "float", 25.0, 0, 80, "Skin", "Folds the ribbon into a V (deg)."),
    P("Frond Droop", "float", 0.0, 0, 2, "Skin", "Bends the ribbon's outer half down, like leaflets hanging "
      "from a palm frond's rachis (x the half width)."),
    P("Material", "slot", "bark", group="Skin", tip="Material slot of the skin."),
    P("Wind Weight", "float", 0.62, 0, 1, "Skin", "How much more the tip sways than the base (blue "
      "vertex colour)."),
]

WELD = [
    P("Weld", "enum", "Fused", group="Weld", options=WELDS,
      tip="Fused: the skin starts on the parent's surface and flares into it like a branch collar. Floating: a "
          "plain tube from the parent's axis (the old behaviour)."),
    P("Weld Length", "float", 1.6, 0, 8, "Weld", "Length of the collar (x the branch radius)."),
    P("Weld Spread", "float", 0.35, 0, 2, "Weld", "How much wider the branch is where it meets its parent "
      "(x its radius)."),
    P("Weld Upper", "float", 0.0, 0, 3, "Weld", "Stretches the joint up along the parent (x the weld radius) "
      "on the side facing the parent's tip, as SpeedTree's welding does (its broadleaf boughs: 0)."),
    P("Weld Lower", "float", 0.0, 0, 3, "Weld", "Stretches the joint down along the parent on the side "
      "facing its base: the bark runs down the trunk below a bough (SpeedTree's broadleaf boughs: 0.31)."),
]

DISPLACEMENT = [
    P("Lobes", "int", 0, 0, 12, "Displacement", "Ridges around the skin (fluted trunks)."),
    P("Lobe Depth", "float", 0.12, 0, 0.6, "Displacement", "Ridge height (x radius), along the node by its curve.",
      curve="profile", default_curve=[[0, 1], [1, 0.25]]),
    P("Lobe Twist", "float", 0.0, -120, 120, "Displacement", "Spirals the ridges (deg per metre)."),
    P("Buttress", "int", 0, 0, 10, "Displacement", "Gathers the root flare into this many buttresses."),
    P("Buttress Depth", "float", 0.7, 0, 2, "Displacement", "How sharply the flare gathers into buttresses."),
    P("Buttress Jitter", "float", 0.0, 0, 1, "Displacement", "Irregular buttresses: random spacing, size and "
      "reach for each (SpeedTree's flare noise)."),
    P("Buttress Pinch", "float", 3.0, 1, 8, "Displacement", "How narrow each buttress ridge is (higher: thin "
      "blades with hollows between)."),
    P("Roughness", "float", 0.0, 0, 0.4, "Displacement", "Irregular bumps and hollows over the skin (x radius)."),
    P("Roughness Scale", "float", 0.5, 0.05, 6, "Displacement", "Size of the irregularities (m)."),
    P("Burls", "float", 0.0, 0, 3, "Displacement", "Swellings (burls, old wounds) per metre."),
    P("Burl Size", "float", 1.2, 0.2, 5, "Displacement", "Burl width (x radius)."),
    P("Burl Height", "float", 0.25, 0, 1.5, "Displacement", "Burl height (x radius)."),
    # Bark relief (SpeedTree's displacement / gnarl look): real geometry, faded out where a detail level has
    # too few sides to draw it
    P("Ridges", "float", 0.0, 0, 0.4, "Displacement", "Depth of the bark's ridges and furrows (x radius): "
      "narrow furrows between broad plates running along the wood."),
    P("Ridge Spacing", "float", 0.12, 0.02, 2, "Displacement", "Distance between ridges around the skin (m); "
      "thick wood gets more of them."),
    P("Ridge Twist", "float", 0.0, -180, 180, "Displacement", "Spiral grain: the ridges turn around the axis "
      "(deg per metre, scaled up on thin nodes so a twig twists as visibly as the trunk)."),
    P("Ridge Wander", "float", 0.35, 0, 1, "Displacement", "How much the ridges meander, merge and fade along "
      "the wood (0: straight even flutes)."),
    P("Gnarl", "float", 0.0, 0, 0.5, "Displacement", "Lumps, hollows and twisted bulges over the skin "
      "(x radius), coherent noise that spirals with the ridges."),
    P("Gnarl Scale", "float", 0.6, 0.05, 6, "Displacement", "Size of the gnarls along the wood (m)."),
    P("Fork Swell", "float", 0.0, 0, 1.5, "Displacement", "The wood swells where a child node leaves it "
      "(x the child's radius), as branch junctions grow."),
    P("Wrinkles", "float", 0.0, 0, 0.3, "Displacement", "Creases in rings around each child node's base on "
      "this node's skin (x radius), like bark folding around a branch."),
]

TEXTURE = [
    P("Tile Width", "float", 1.2, 0.05, 10, "Texture", "Width of one bark texture repeat around the skin (m); "
      "thinner nodes repeat fewer times, at least once."),
    P("Tile Aspect", "float", 0.0, 0.0, 8, "Texture", "Height of a repeat / its width; 0 takes the bark "
      "texture's own shape (stock barks are 4 x taller than wide). Repeats keep it on every node, thick or "
      "thin."),
    P("UV Twist", "float", 0.0, -120, 120, "Texture", "Spirals the bark texture (deg per metre)."),
    P("Random Offset", "bool", True, group="Texture", tip="Shifts each node's texture randomly so neighbours "
      "don't repeat the same pattern."),
]

BRANCH_LOD = [
    P("Sides", "int", 5, 3, 32, "Detail Levels", "Most sides around (near detail)."),
    P("Mid Sides", "int", 4, 3, 32, "Detail Levels", "Most sides around (middle detail)."),
    P("Far Sides", "int", 3, 3, 32, "Detail Levels", "Most sides around (far detail)."),
    P("Segments", "int", 4, 1, 80, "Detail Levels", "Most segments along a node (near detail)."),
    P("Mid Segments", "int", 2, 1, 80, "Detail Levels", "Most segments along a node (middle detail)."),
    P("Far Segments", "int", 1, 1, 80, "Detail Levels", "Most segments along a node (far detail)."),
    P("Min Radius", "float", 0.0, 0, 1, "Detail Levels", "Thinner nodes get no skin at near detail (m)."),
    P("Mid Keep %", "float", 100.0, 0, 100, "Detail Levels", "Share of nodes kept at middle detail "
      "(the thickest)."),
    P("Far Keep %", "float", 100.0, 0, 100, "Detail Levels", "Share of nodes kept at far detail."),
]

LEAF = [
    P("Size", "float", 1.2, 0.05, 10, "Leaves", "Card length (m).", curve="parent", var=True),
    P("Orientation", "enum", "Cluster", group="Leaves", options=ORIENTATIONS,
      tip="Cluster: sprays around the twigs facing out. Herringbone: flat sprays along the parent in a "
          "shallow V (conifers). Upright: standing cards."),
    P("Spread", "float", 0.5, 0, 1, "Leaves", "How freely cards turn away from their parent."),
    P("Start Angle", "float", 0.0, -180, 180, "Leaves", "Tilts cards away from the parent's direction "
      "(deg).", curve="parent", var=True),
    P("Normal Bend", "float", 0.55, 0, 1, "Leaves", "Bends the card normals out of the crown so the "
      "foliage shades like one volume."),
    P("Hang", "float", 0.0, 0, 1, "Leaves", "Turns cards to hang down from their stem: 1 hangs straight "
      "down (racemes, limp young leaves, catkins)."),
    P("Sky Influence", "float", 0.0, 0, 1, "Leaf Orientation", "Turns each card's face towards the sky, as "
      "leaves turn to the light (SpeedTree's broadleaf templates use 0.7-1).", curve="parent"),
    P("Face Out", "float", 0.0, 0, 1, "Leaf Orientation", "Turns each card's face away from its parent "
      "branch, so sprays open outwards.", curve="parent"),
    P("Align", "float", 0.0, 0, 1, "Leaf Orientation", "Turns each card's length along its parent "
      "branch (leaves pointing towards the tip)."),
    P("Overlap Cull %", "float", 0.0, 0, 100, "Leaf Orientation", "Removes cards whose centre lies within "
      "this % of a card length from a card kept before them (thins clumps, saves triangles; the same "
      "cards on every detail level)."),
    P("Wrinkle", "float", 0.0, 0, 0.3, "Leaf Mesh", "Random bumps across the card (x its length; needs "
      "Card Segments > 1 to show along it)."),
    P("Parent Puffiness", "float", 0.0, 0, 1, "Leaf Lighting", "Bends the normals away from an anchor on "
      "the parent branch, so each spray shades like one rounded clump instead of flat cards."),
    P("Puff Anchor", "enum", "Middle", group="Leaf Lighting", options=("Middle", "Base", "Tip", "Nearest"),
      tip="Where on the parent branch the puffiness centre sits. Nearest: the point each card grows from "
          "(rounds the sprays around their twig)."),
    P("Puffiness", "float", 0.0, 0, 1, "Leaf Lighting", "Bends each card's normals away from its own "
      "centre: cards look slightly domed."),
    P("Unify", "float", 0.0, 0, 1, "Leaf Lighting", "Gives every vertex of a card the card's average "
      "normal: folded and curled cards shade as one leaf."),
    P("Card Segments", "int", 1, 1, 8, "Leaf Mesh", "Rows of each card at near detail: more rows bend "
      "smoothly (middle detail uses half, far detail one)."),
    P("Curvature", "float", 0.0, -1.5, 1.5, "Leaf Mesh", "Bends the cards along their length (+ curls the tip "
      "towards their face)."),
    P("Fold", "float", 0.0, 0, 1, "Leaf Mesh", "Folds the cards along their middle into a V."),
    P("Card Twist", "float", 0.0, -180, 180, "Leaf Mesh", "Twists the cards from stem to tip (deg)."),
    P("Material", "slot", "leaves", group="Leaves", tip="Leaf material slot."),
    P("Far Material", "slot", "leaves_distant", group="Leaves",
      tip="Material at far detail (a simpler leaf texture with the same layout); empty = Material."),
    P("Mid Keep %", "float", 50.0, 0, 100, "Detail Levels", "Share of cards kept at middle detail."),
    P("Far Keep %", "float", 22.0, 0, 100, "Detail Levels", "Share of cards kept at far detail."),
    P("Grow Scale", "bool", True, group="Detail Levels", tip="Kept cards grow so the crown keeps its "
      "volume at lower detail."),
]

CAP = [
    P("Cap Length", "float", 1.6, 0.2, 6, "Cap", "Length of the closing dome (x the tip radius)."),
    P("Rings", "int", 2, 1, 6, "Cap", "Rings of the dome at near detail."),
    P("Far Caps", "bool", False, group="Cap", tip="Also cap at far detail."),
]

FRUIT = [
    P("Shape", "enum", "Sphere", group="Fruit", options=FRUIT_SHAPES,
      tip="Sphere (coconut, breadfruit), Ovoid (areca nut), Drupe (mango: a flattened, kidney-shaped "
          "egg), Pear, Pod (long cylinder: golden shower), Flat Pod (beans)."),
    P("Length", "float", 0.15, 0.01, 2, "Fruit", "Fruit length (m).", curve="parent", var=True),
    P("Width %", "float", 100.0, 5, 200, "Fruit", "Width as % of the length."),
    P("Bend", "float", 0.0, -1, 1, "Fruit", "Curves the fruit along its length (pods, drupes)."),
    P("Cluster", "int", 1, 1, 60, "Fruit", "Fruits in each bunch (one bunch per node)."),
    P("Cluster Spread", "float", 0.6, 0, 4, "Fruit", "How far a bunch spreads (x the fruit width)."),
    P("Stalk", "float", 0.05, 0, 2, "Fruit", "Stalk length (m) each fruit hangs from."),
    P("Hang", "float", 0.85, 0, 1, "Fruit", "0: fruits point along their branch; 1: they hang straight down."),
    P("Material", "slot", "fruit", group="Fruit", tip="Material slot of the fruit (u around, v along)."),
    P("Stalk Material", "slot", "bark", group="Fruit", tip="Material slot of the stalks."),
    P("Fruit Sides", "int", 8, 3, 24, "Detail Levels", "Sides around a fruit at near detail (fewer further "
      "away)."),
    P("Fruit Rings", "int", 6, 2, 16, "Detail Levels", "Rings along a fruit at near detail."),
    P("Mid Keep %", "float", 100.0, 0, 100, "Detail Levels", "Share of fruits kept at middle detail."),
    P("Far Keep %", "float", 0.0, 0, 100, "Detail Levels", "Share of fruits kept at far detail."),
]

TREE = [
    P("Sink", "float", 0.4, 0, 3, "Tree", "How far the base reaches below the ground (m)."),
    P("Detail Scale %", "float", 100.0, 25, 400, "Detail Levels", "Scales the pixel sizes at which the "
      "game switches detail levels."),
    P("Mid Min Radius", "float", 0.025, 0, 1, "Detail Levels", "Thinner branches lose their skin at "
      "middle detail (m)."),
    P("Far Min Radius", "float", 0.05, 0, 1, "Detail Levels", "Thinner branches lose their skin at far "
      "detail (m)."),
    P("Collision", "enum", "Trunk", group="Collision", options=COLLISIONS,
      tip="Trunk: a convex prism around the lower first trunk, so vehicles hit the trunk, not the crown. "
      "Bark Mesh: every wood surface of the middle detail level (roots, logs, stumps to climb over)."),
    P("Collision Radius %", "float", 90.0, 20, 200, "Collision", "Prism radius as % of the trunk."),
    P("Collision Height", "float", 10.0, 0.5, 40, "Collision", "Highest prism top (m; at most half the "
      "tree)."),
]

TYPES = {
    "Tree": TREE,
    "Branch": GENERATION + SPINE + SKIN + WELD + DISPLACEMENT + TEXTURE + BRANCH_LOD,
    "Leaf": GENERATION + LEAF,
    "Cap": CAP,
    "Fruit": GENERATION + FRUIT,
}
# Variants of a type with other defaults (shown as their own types in the editor)
ALIASES = {
    "Frond": ("Branch", {"Skin": "Frond", "Material": "leaves", "Radius %": 15.0, "Gravity": 0.6,
                         "Sides": 3, "Segments": 6, "Mid Segments": 3, "Far Segments": 2}),
    "Knot": ("Branch", {"Length": 0.25, "Length %": 0.0, "Start Angle": 85.0, "Radius %": 45.0,
                        "Radius By Length": 0.0, "Taper": 0.6, "Gravity": 0.0, "Noise": 0.0, "Count": 3.0,
                        "Mode": "Flood", "Sides": 7, "Segments": 3, "Mid Keep %": 0.0, "Far Keep %": 0.0,
                        "Weld Spread": 0.9, "Weld Length": 2.0, "Roughness": 0.08}),
    "Roots": ("Branch", {"Mode": "Absolute", "Count": 6.0, "First %": 0.0, "Last %": 4.0, "Azimuth": "Even",
                         "Rotation Jitter": 20.0, "Length": 2.5, "Length %": 0.0, "Start Angle": 100.0,
                         "Gravity": 0.6, "Noise": 0.3, "Noise Smoothness": 0.8, "Curl": 20.0,
                         "Curl Twist": 70.0, "Ground Hug": 1.0, "Ground Depth": 0.6, "Radius %": 36.0,
                         "Radius By Length": 0.3, "Taper": 0.9, "Wind Weight": 0.0, "Weld Spread": 0.6,
                         "Weld Length": 2.5, "Squash": 0.8, "Sides": 7, "Mid Sides": 5, "Far Sides": 4,
                         "Segments": 7, "Mid Segments": 3, "Far Segments": 2, "Mid Keep %": 100.0,
                         "Far Keep %": 0.0}),
}
CHILDREN = {"Tree": ("Branch", "Frond"),
            "Branch": ("Branch", "Frond", "Knot", "Roots", "Leaf", "Fruit", "Cap"),
            "Frond": ("Leaf", "Fruit", "Cap", "Branch"), "Knot": ("Cap", "Branch"), "Roots": ("Roots", "Knot", "Cap"),
            "Leaf": (), "Cap": (), "Fruit": ()}
ALL_TYPES = ["Branch", "Frond", "Knot", "Roots", "Leaf", "Fruit", "Cap"]


def base_type(t):
    return ALIASES[t][0] if t in ALIASES else t


def schema(t):
    return TYPES[base_type(t)]


def prop_defs(t):
    return {d.name: d for d in schema(t)}


def type_defaults(t):
    out = {d.name: d.default for d in schema(t)}
    if t in ALIASES:
        out.update(ALIASES[t][1])
    return out


# ---------------------------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------------------------

class Value:
    """A resolved property: base value, random range and curve."""
    __slots__ = ("v", "var", "curve")

    def __init__(self, v, var=0.0, curve=None):
        self.v, self.var, self.curve = v, var, curve

    def at(self, x=None, rng=None):
        """Value at curve position x, plus a random draw within +-var when rng is given."""
        y = self.v
        if isinstance(y, (int, float)) and not isinstance(y, bool):
            if self.curve is not None and x is not None:
                y = y * curves.evaluate(self.curve, x)
            if self.var and rng is not None:
                y = y + self.var * rng.uniform(-1.0, 1.0)
        return y


def resolve(gen):
    """{name: Value} for a generator, defaults filled in."""
    defs = prop_defs(gen["type"])
    dflt = type_defaults(gen["type"])
    out = {}
    stored = gen.get("props", {})
    for name, d in defs.items():
        raw = stored.get(name, dflt[name])
        curve = [list(p) for p in d.default_curve] if d.default_curve else None
        var = 0.0
        if isinstance(raw, dict):
            v = raw.get("v", dflt[name])
            var = float(raw.get("var", 0.0) or 0.0)
            if "curve" in raw:
                curve = raw["curve"]
        else:
            v = raw
        out[name] = Value(_coerce(d, v), var, curve if d.curve else None)
    return out


def _coerce(d, v):
    try:
        if d.kind == "float":
            return float(v)
        if d.kind == "int":
            return int(round(float(v)))
        if d.kind == "bool":
            return bool(v)
        if d.kind == "enum":
            return v if v in d.options else d.default
        return str(v or "")
    except (TypeError, ValueError):
        return d.default


def get_raw(gen, name):
    """(v, var, curve) as stored or defaulted (curve None = the type's default curve)."""
    d = prop_defs(gen["type"])[name]
    dflt = type_defaults(gen["type"])[name]
    raw = gen.get("props", {}).get(name, dflt)
    if isinstance(raw, dict):
        return raw.get("v", dflt), float(raw.get("var", 0.0) or 0.0), raw.get("curve")
    return raw, 0.0, None


def set_value(gen, name, v=None, var=None, curve=False):
    """Set any of value / var / curve (curve=False: unchanged; None: back to the default curve).
    Keeps the stored form minimal: a plain value when there is no range or own curve, nothing when
    everything is at the default."""
    d = prop_defs(gen["type"])[name]
    dflt = type_defaults(gen["type"])[name]
    cv, cvar, ccurve = get_raw(gen, name)
    if v is not None:
        cv = _coerce(d, v)
    if var is not None:
        cvar = float(var)
    if curve is not False:
        ccurve = curves.normalize(curve) if curve is not None else None
        if ccurve is not None and d.default_curve and ccurve == [list(p) for p in d.default_curve]:
            ccurve = None
        if ccurve is not None and not d.default_curve and curves.is_flat(ccurve):
            ccurve = None
    props = gen.setdefault("props", {})
    if not cvar and ccurve is None:
        if cv == dflt:
            props.pop(name, None)
        else:
            props[name] = cv
    else:
        entry = {"v": cv}
        if cvar:
            entry["var"] = cvar
        if ccurve is not None:
            entry["curve"] = ccurve
        props[name] = entry


def effective_curve(gen, name):
    d = prop_defs(gen["type"])[name]
    _v, _var, c = get_raw(gen, name)
    if c is not None:
        return curves.normalize(c)
    return [list(p) for p in d.default_curve] if d.default_curve else [[0.0, 1.0], [1.0, 1.0]]


def is_default(gen, name):
    return name not in gen.get("props", {})


# ---------------------------------------------------------------------------------------------
# Generators and the document
# ---------------------------------------------------------------------------------------------

def new_id(doc=None):
    used = {g["id"] for g in (doc or {}).get("generators", [])} | {f["id"] for f in (doc or {}).get("forces", [])}
    while True:
        i = "g" + uuid.uuid4().hex[:6]
        if i not in used:
            return i


def make_generator(doc, type_, parent, name=None, props=None, seed=None):
    g = {"id": new_id(doc), "type": type_, "name": name or type_, "parent": parent, "enabled": True,
         "seed": int(seed if seed is not None else uuid.uuid4().int % 100000), "props": {}}
    for k, v in (props or {}).items():
        if isinstance(v, dict):
            set_value(g, k, v.get("v"), v.get("var"), v.get("curve", False))
        else:
            set_value(g, k, v)
    return g


def root(doc):
    for g in doc.get("generators", []):
        if g["type"] == "Tree":
            return g
    return None


def by_id(doc):
    return {g["id"]: g for g in doc.get("generators", [])}


def children(doc, gid):
    return [g for g in doc.get("generators", []) if g.get("parent") == gid]


def descendants(doc, gid):
    out = []
    stack = [gid]
    while stack:
        cur = stack.pop()
        for c in children(doc, cur):
            out.append(c)
            stack.append(c["id"])
    return out


def ordered(doc):
    """Generators parents-first, siblings in document order (the growth order)."""
    out = []
    r = root(doc)
    if r is None:
        return out

    def walk(g):
        out.append(g)
        for c in children(doc, g["id"]):
            walk(c)
    walk(r)
    return out


def depth(doc, gid):
    ids = by_id(doc)
    d = 0
    g = ids.get(gid)
    while g is not None and g.get("parent"):
        g = ids.get(g["parent"])
        d += 1
    return d


def can_parent(parent_type, child_type):
    return child_type in CHILDREN.get(parent_type, ())


def remove(doc, gid):
    gone = {gid} | {g["id"] for g in descendants(doc, gid)}
    doc["generators"] = [g for g in doc["generators"] if g["id"] not in gone]
    for f in doc.get("forces", []):
        f["generators"] = [x for x in f.get("generators", []) if x not in gone]
    edits = doc.get("edits") or {}
    for k in list(edits):
        if any(part.split(":")[0] in gone for part in k.split("/")):
            del edits[k]
    if "edits" in doc and not doc["edits"]:
        del doc["edits"]


def duplicate(doc, gid):
    """Copy a generator and its subtree under the same parent; returns the new top generator."""
    src = by_id(doc)[gid]
    mapping = {}
    new = []
    for g in [src] + descendants(doc, gid):
        c = copy.deepcopy(g)
        c["id"] = new_id({"generators": doc["generators"] + new})
        mapping[g["id"]] = c["id"]
        new.append(c)
    for c in new:
        if c["parent"] in mapping:
            c["parent"] = mapping[c["parent"]]
    new[0]["name"] = src["name"] + " copy"
    i = doc["generators"].index(src)
    doc["generators"][i + 1:i + 1] = new
    return new[0]


def move(doc, gid, new_parent, index=None):
    """Relink a generator (and its subtree) under new_parent; refuses cycles and invalid types."""
    ids = by_id(doc)
    g, p = ids.get(gid), ids.get(new_parent)
    if g is None or p is None or g["type"] == "Tree":
        return False
    if new_parent == gid or new_parent in {d["id"] for d in descendants(doc, gid)}:
        return False
    if not can_parent(p["type"], g["type"]):
        return False
    g["parent"] = new_parent
    if index is not None:
        sub = [g] + descendants(doc, gid)
        rest = [x for x in doc["generators"] if x not in sub]
        sibs = [x for x in rest if x.get("parent") == new_parent]
        if index < len(sibs):
            at = rest.index(sibs[index])
        else:
            last = sibs[-1] if sibs else p
            tail = [last] + descendants({"generators": rest}, last["id"])
            at = max(rest.index(x) for x in tail) + 1
        doc["generators"] = rest[:at] + sub + rest[at:]
    return True


def new_force(doc, type_="Direction"):
    return {"id": new_id(doc), "type": type_, "name": type_, "position": [0.0, 0.0, 8.0],
            "direction": [1.0, 0.0, 0.0], "strength": 1.0, "radius": 0.0, "generators": []}


def validate(doc):
    """Problems as text (empty when the document grows)."""
    out = []
    r = root(doc)
    if r is None:
        return ["The tree has no root generator."]
    ids = by_id(doc)
    for g in doc["generators"]:
        if g is r:
            continue
        p = ids.get(g.get("parent"))
        if p is None:
            out.append(f"{g['name']}: parent missing.")
        elif not can_parent(p["type"], g["type"]):
            out.append(f"{g['name']}: a {g['type']} can't grow on a {p['type']}.")
    if "bark" not in doc.get("materials", {"bark": 1}):
        out.append("The tree needs a 'bark' material slot (collision and caps use it).")
    return out


# ---------------------------------------------------------------------------------------------
# Hand edits of single nodes (Node mode)
# ---------------------------------------------------------------------------------------------
# A node's key is its path of (generator id : placement index) from the trunk, e.g. "g01:0/g02:3/g04:1".
# Placements are counted before knockout, so knocking out or deleting a node never renames its siblings;
# changing a generator's Count / Mode renumbers its nodes (as in SpeedTree, edits then land elsewhere).
EDIT_DEFAULTS = {"pitch": 0.0, "yaw": 0.0, "bend": 0.0, "length": 100.0, "radius": 100.0, "deleted": False}
EDIT_RANGES = {"pitch": (-180.0, 180.0), "yaw": (-180.0, 180.0), "bend": (-360.0, 360.0), "length": (5.0, 400.0),
               "radius": (5.0, 400.0)}


def node_edit(doc, key):
    """The edit of a node with defaults filled in."""
    out = dict(EDIT_DEFAULTS)
    out.update((doc.get("edits") or {}).get(key, {}))
    return out


def set_node_edit(doc, key, **fields):
    """Change fields of a node's edit; the entry is dropped when everything is back at the default."""
    edits = doc.setdefault("edits", {})
    e = dict(edits.get(key, {}))
    for k, v in fields.items():
        if k not in EDIT_DEFAULTS:
            raise KeyError(k)
        if k == "deleted":
            v = bool(v)
        else:
            lo, hi = EDIT_RANGES[k]
            v = float(min(max(float(v), lo), hi))
        if v == EDIT_DEFAULTS[k]:
            e.pop(k, None)
        else:
            e[k] = v
    if e:
        edits[key] = e
    else:
        edits.pop(key, None)
    if not edits:
        doc.pop("edits", None)


def clear_node_edits(doc, key=None):
    """Forget one node's edit (and its descendants'), or all edits."""
    if key is None:
        doc.pop("edits", None)
        return
    edits = doc.get("edits") or {}
    for k in [k for k in edits if k == key or k.startswith(key + "/")]:
        del edits[k]
    if not edits:
        doc.pop("edits", None)
