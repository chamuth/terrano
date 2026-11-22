# Example projects

Open any of these with **File > Open** (pick the `.terrano` file). Each one is a normal project folder, so you can edit and save it, or use **Save As** to start your own map from it.

The previews are top-down: terrain shaded by its ground cover (or height), water in blue, trees in dark green, boulders as pale grey specks, roads coloured by class (A orange, B white, C brown), bridges in cyan, and guardrails as light dots.

Materials, trees, rocks, grass and roadside models use official BeamNG content (the template, italy, utah, johnson_valley, west_coast_usa and east_coast_usa levels and the game's common art), so **File > Create BeamNG Level** turns any of them into a level that needs no extra mods. Browse alternatives in the Asset Browser and drop them onto the fields.

To rebuild the examples (for example after changing node defaults), run `python examples/build_examples.py` from the repo root.

## Rolling Hills (basics)

![Rolling Hills (basics)](Rolling_Hills/preview.png)

The smallest useful stack: two noise layers added together and a smoothing pass. Start here to learn how generator layers combine.

`Rolling_Hills/Rolling_Hills.terrano`: 2 km map at 512x512, heights -94 to 70 m.

Things to try:

- Select a generator and change Scale/Amplitude to see each layer's role.
- Generators run top to bottom; Operation decides how each combines with the result so far.
- Disable the Smooth filter to compare.

## Alpine Lakes

![Alpine Lakes](Alpine_Lakes/preview.png)

Ridged mountains with hydraulic and thermal erosion, deep glacial-style lakes and rivers, a conifer forest that stops at the treeline, rock painted on cliffs, and boulder fields and scree below the cliffs and above the trees.

`Alpine_Lakes/Alpine_Lakes.terrano`: 4 km map at 512x512, heights -468 to 261 m.

Generates: 17 river segments, 8 lakes, 0 swamp pools; 135,523 trees, shrubs and plants; 30,242 rocks (6,487 boulders).

Things to try:

- Water comes before Foliage, so trees keep out of rivers and lakes (Water Clearance).
- Foliage > Treeline (Height %) and each tier's Treeline Effect shape the tree line.
- Foliage > Rocks: Min Slope, Cliff Reach and Clustering decide where boulders and stones pile up.
- Ground Cover layer 7 paints rocky dirt on the Erosion's talus debris (Erosion Map: Debris), layer 8 rock on cliffs by slope; layer 3's dry grass grows only on sun-facing slopes (Aspect).

## Coastal Highway

![Coastal Highway](Coastal_Highway/preview.png)

Hills that fall into the sea. A Water node sets the sea level, the main road network routes around the bays (Water Crossing Cost), and guardrails appear where the road runs above the drop to the shore. Ground cover paints a dirt shoreline with the Water filter.

`Coastal_Highway/Coastal_Highway.terrano`: 4 km map at 512x512, heights -58 to 380 m.

Generates: 6 river segments, 0 lakes, 0 swamp pools, sea at 94 m; 15 roads (A 18.2 km, B 4.2 km, C 1.6 km), 11 bridges; road widths A 7-9 m, B 4.75-6.25 m, C 2.5-3.5 m; 630,604 trees, shrubs and plants; 536,917 rocks (36,917 boulders); roadside: 390 guardrails, 651 poles, 35 curve signs, 28 junction lamps.

Things to try:

- Water > Sea Level decides the coastline; BeamNG gets a WaterPlane at that height.
- Road Network > Water Crossing Cost: lower it to let roads bridge across inlets.
- Roadside > Guardrail Min Drop controls how much drop earns a guardrail.

## Forest Rally Stage

![Forest Rally Stage](Forest_Rally_Stage/preview.png)

Twisty back roads and trails through dense, patchy woodland: a playground for rally stages. Few main roads, many B/C roads with steep grades, curve warning signs and wooden poles.

`Forest_Rally_Stage/Forest_Rally_Stage.terrano`: 3 km map at 512x512, heights -149 to 140 m.

Generates: 6 river segments, 0 lakes, 0 swamp pools; 25 roads (A 6.6 km, B 10.7 km, C 7.4 km), 18 bridges; road widths A 8-8.25 m, B 4.75-6.25 m, C 2.5-3.5 m; 229,370 trees, shrubs and plants; 6,885 rocks (813 boulders); roadside: 343 guardrails, 489 poles, 30 curve signs, 35 junction lamps.

Things to try:

- B and C roads have higher Max Grade % and low Straightness, so they twist and climb.
- Roadside > Curve Sign Warn Radius sets how tight a bend must be to get a sign.
- Foliage > Road Clearance keeps trees off the verges; lower it for a tighter tunnel of trees.

## Rock Crawl Trails (4x4)

![Rock Crawl Trails (4x4)](Rock_Crawl_Trails/preview.png)

A small, rugged granite basin crossed by off-road trails you can only crawl up in low range 4WD. The trails are allowed grades up to 50%, follow the ground with almost no earthworks (no smoothing, no camber, at most 1.2 m of cut or fill), and cross the creeks on low fills instead of bridges. Rock steps and embedded boulders are added after the roads are carved, so the trail surface gets ledges and humps too, and clustered rock gardens sit right on the trails. Stretches of the trails turn into rutted, waterlogged mud holes. A gravel track leads in; tight pines and boulder piles line the trails.

`Rock_Crawl_Trails/Rock_Crawl_Trails.terrano`: 1.5 km map at 1024x1024, heights -68 to 140 m.

Generates: 9 river segments, 0 lakes, 0 swamp pools; 25 roads (A 0.0 km, B 1.3 km, C 6.1 km), 0 bridges; road widths B 4.75-4.75 m, C 2.75-3.75 m; 37,505 trees, shrubs and plants; 27,566 rocks (9,008 boulders).

Things to try:

- Road Network > C Max Grade % and C Straightness set how steeply and directly the trails attack the slopes; C Profile Smoothing 0 keeps every bump of the ground.
- Earthworks > Max Cut/Fill is low, so trails ride over the terrain instead of cutting benches into it; raise it for easier trails.
- Rock Steps and Embedded Boulders come after the Road Network: they roughen the trail surfaces too. Their Amplitude is the difficulty knob (disable them for a gentle 4x4 track).
- The map is 1.5 km at 1024 (1.47 m terrain squares), fine enough for BeamNG to keep the rock steps: the export runs at the same resolution, so the trails aren't re-carved smooth.
- On the Trails is a Mask of the trails' surfaces (Feature Type: C Road Surface). The Trail Rocks node inside it has Avoid Roads off, so its rock gardens land on the trails as obstacles; Rocks Density /ha and Clustering set how many and how bunched up.
- Foliage > Road Clearance is 0.3 m: pines and boulders sit right at the trail edge.
- Variety: Pines & Boulders picks species by the ground under each tree (Types by Material): Douglas firs, Scots pines and aspens on forest_floor, radiata pines and junipers on the dry sun-facing Grass3, ancient junipers and weathered pines on RockyDirt and rock. Rocks mix four granite-like families (eca, pac, NZ jagged, desert) with wide scale ranges; all are official game content.
- Mud holes: Trails > C Mud % turns a quarter of every trail into rutted mud wallows (sections of about C Mud Length, preferring dips and flatter ground) on the same road: the trail runs into them over 8 m. C Rut Depth sets the ruts (holes reach twice that, left and right independently). They are painted with the Mud terrain material (BeamNG's MUD ground model: wheels sink and slip) and get mud, rut and muddy-water decals (the Mud group); C Mud Puddles /km scatters more puddles along the dry trail.
- Outside the Mud and Not in the Mud are inverted Mud Sections masks: the rock noise and the trail rocks stay out of the mud holes. Away from the Creeks (an inverted Water mask) keeps the rock noise off the creek beds and banks: terrain changed after a Water node no longer matches the river surfaces, which then sink under ground or float.

## Desert Mesas

![Desert Mesas](Desert_Mesas/preview.png)

Flat-topped mesas from a plateau noise and the Terrace filter, sparse juniper scrub, desert boulders piled below the mesa ledges, and a dry ground palette. Shows how to repurpose the default layers for another biome.

`Desert_Mesas/Desert_Mesas.terrano`: 3 km map at 512x512, heights -122 to 122 m.

Generates: 14 roads (A 14.1 km, B 5.2 km, C 6.1 km), 12 bridges; road widths A 7.25-8.75 m, B 5.25-6.25 m, C 2.75-3.5 m; 34,169 trees, shrubs and plants; 13,017 rocks (3,344 boulders); roadside: 389 guardrails, 568 poles, 54 curve signs.

Things to try:

- The Terrace filter's Step Count and Smoothness shape the mesa ledges.
- Foliage: Canopy and Small Trees are disabled; Shrubs and Clutter use the 'Open' habitat.
- Foliage > Rocks uses the Johnson Valley desert rocks; Boulder % sets the share of big ones.
- Ground Cover: layer materials and preview colours are free to change (export-only). Layer 7 paints rocky dirt on the debris the Thermal filter piles below the ledges (Erosion Map: Debris).
- Shrubs prefer shaded slopes (Aspect Preference); Clutter seeds around them (Seeding).

## Badlands Strata

![Badlands Strata](Badlands_Strata/preview.png)

Layered sedimentary badlands, built with the techniques of Houdini's strata and slump and Gaea's selective erosion: tilted rock layers, of which the hard ones resist erosion and stand as ledges, rain that falls mostly on the windward slopes, alluvial fans where the gullies reach the plain, sediment slumped into the gaps between the channels, and a flow warp that feathers the channels.

`Badlands_Strata/Badlands_Strata.terrano`: 3 km map at 512x512, heights -221 to 193 m.

Things to try:

- Strata > Dip / Dip Azimuth tilt the layers; Hard Fraction and Strata Contrast set how many ledges form and how sharp they are.
- Erosion > Rock & Rain: Hardness Source 'Preceding Strata' makes the hard bands erode less; try Rain Source 'Windward' with another Wind Azimuth.
- Erosion > Valleys: Base Level % stops the valleys at the plain and fills basins below it; Inhibition builds the fans.
- Ground Cover: the 'Ledges' layer paints rock where Strata Hardness is high, 'Fans' gravel on the deposition. Select a layer and press Solo to see where it paints.

## Masked Biomes

![Masked Biomes](Masked_Biomes/preview.png)

Masks scope nodes to part of the map. A height mask splits lowland broadleaf forest from highland conifers, and a circular mask adds a volcano-like peak only in the middle.

`Masked_Biomes/Masked_Biomes.terrano`: 3 km map at 512x512, heights -87 to 153 m.

Generates: 3 river segments, 3 lakes, 0 swamp pools; 180,450 trees, shrubs and plants; 3,543 rocks (459 boulders).

Things to try:

- Nodes inside a Mask only affect the masked area (soft edges blend).
- Feature masks (Height / Slope / Curvature) follow the terrain above them in the stack.
- Each Foliage node has its own tiers and item types, so biomes can use different trees.
- Ground Cover layer 6 paints mud on the silt the Erosion deposits in the valleys (Erosion Map: Deposition).

## Lake District (full BeamNG pipeline)

![Lake District (full BeamNG pipeline)](Lake_District/preview.png)

Everything together, ready for File > Create BeamNG Level: lakes, rivers and swamps, a road network that bridges water, forests, painted ground cover, and roadside guardrails, poles, signs and lamps. Use it as a template for a complete drivable level.

`Lake_District/Lake_District.terrano`: 4 km map at 1024x1024, heights -218 to 131 m.

Generates: 15 river segments, 7 lakes, 174 swamp pools; 21 roads (A 16.0 km, B 12.9 km, C 2.7 km), 25 bridges; road widths A 7.25-8.75 m, B 5-6 m, C 2.5-3.5 m; 227,916 trees, shrubs and plants; 10,001 rocks (1,410 boulders); roadside: 1791 guardrails, 762 poles, 36 curve signs, 32 junction lamps.

Things to try:

- Order matters: Water -> Roads -> Foliage -> Ground Cover -> Roadside.
- Bridges appear in cyan on the road overlay; Road Network > Bridges controls them.
- Each road gets its own width within the class's Width Variation %. In BeamNG, roads get edge blends (grass or dirt from the ground beside them), wear overlays, and dirt tracked onto the asphalt where trails join.
- Ground Cover: rocky dirt where the Erosion wore the soil away (layer 7, Erosion Map: Wear), dry grass on sun-facing slopes (layer 3, Aspect), and leaves, mud and gravel decals per layer.
- File > Create BeamNG Level builds a complete level from it; asset fields use official game content, so it loads with no extra mods.

## Rural County (settlements)

![Rural County (settlements)](Rural_County/preview.png)

A river valley settled the way roads grow: one town by the river, villages a few km out, hamlets and farmsteads around them, an industrial yard, and fuel stations by the town gates and along the main roads. Settlement nodes come before the Road Network, which only connects them (plus two through roads off the map); the Buildings node after it fills the lots along the carved streets with east_coast_usa houses, shops, a church, farms and gas stations, each lot a BeamNG prefab.

`Rural_County/Rural_County.terrano`: 4 km map at 1024x1024, heights -106 to 85 m.

Generates: 34 river segments, 4 lakes, 0 swamp pools; 24 roads (A 9.6 km, B 6.6 km, C 8.1 km), 3 bridges; road widths A 7.75-9 m, B 4.75-5.5 m, C 2.5-3.5 m; 160,478 trees, shrubs and plants; 4,143 rocks (713 boulders); 1 towns; 3 villages; 3 hamlets; 10 farmsteads; 1 industrial yards; 201 building lots (6 fuel stations and services); roadside: 230 guardrails, 432 poles, 42 curve signs, 40 junction lamps.

Things to try:

- Select Towns and change Pattern (Grid / Crossroads / Linear) or Radius: the roads follow.
- Swap the Houses slot for your own lot templates, prefabs or single models (Asset Browser > Lot Templates / Prefabs); that re-places the buildings without re-routing a road.
- Place Sites on a Settlement node to put a village exactly where you want it.
- Farmland is a Mask feature: the Fields ground cover paints crops only on the farms' fields.
- Look at it in the Real view, or File > Create BeamNG Level to drive through it.

## Sri Lankan Lowlands (custom trees)

![Sri Lankan Lowlands (custom trees)](Sri_Lankan_Lowlands/preview.png)

Wet-zone lowland hills with a river, coconut groves on the low ground, village home gardens of mango, breadfruit, neem and Na trees, Kumbuk along the river banks, and flowering trees (rain tree, golden shower, yellow-flame, pink tabebuia, asoka) scattered through them. All twelve trees are made with the Tree Editor at their real dimensions (checked against reference photos) and saved in the project. Their leaf, flower and frond textures are rendered from 3D sprays at true size by `examples/plant_painter.py`, which also paints the palm bark and fruit skins. Coconuts, mangoes, breadfruit and pods are Fruit generator meshes, and the broadleaf bark reuses the game's own tree bark, tinted per species.

`Sri_Lankan_Lowlands/Sri_Lankan_Lowlands.terrano`: 2 km map at 512x512, heights -40 to 29 m.

Generates: 14 river segments, 0 lakes, 0 swamp pools; 10 roads (A 3.3 km, B 2.8 km, C 1.5 km), 0 bridges; road widths A 8.25-8.25 m, B 5.25-6 m, C 2.75-3.5 m; 56,580 trees, shrubs and plants.

Things to try:

- File > Tree Editor lists the twelve trees (sl_pol, sl_puwak, sl_na, ...): pick 'Human (1.9 m)' in the toolbar to see them at scale, select a generator, change it and press Build to update every Foliage node that names the tree.
- Foliage Item Types name a tree (sl_amba), which stands for all its variants (sl_amba_v0..v2).
- Fruits are Fruit generators (shape, length, bunch size, stalk, hang) with their own material slot; flowers are Leaf generators on their own slots: disable Racemes in Ehela to see it out of bloom.
- Golden shower racemes and the limp young leaves of Na, mango and asoka are leaf cards with Hang.
- The palms are a Trunk with Frond generators at its tip (Mode: Tip); Frond Droop hangs the leaflets from each rachis, and a second Frond generator adds the dead fronds.
- Kumbuk grows only on the river banks: its Foliage node sits under a Water feature mask.

## Sri Lankan Dry Zone (safari)

![Sri Lankan Dry Zone (safari)](Sri_Lankan_Dry_Zone/preview.png)

A dry-zone national park in the style of Yala and Wilpattu: flat scrub plains broken by granite inselbergs, old irrigation tanks with drowned trees standing in them, grassy villus (seasonal marsh pools), a river lined with Kumbuk, and red laterite jeep tracks with muddy wallows where they dip. The forest is the dry-zone mosaic: Palu, Weera, satinwood and wood apple, with neem and golden shower in the open and thorny Andara scrub on the plains. These trees are made with the Tree Editor and saved in the project; shrubs and plants come from jungle_rock_island. The 11 terrain materials are imported from photo-scanned ground textures (ambientCG, Poly Haven, Poliigon) by `examples/dry_zone_materials.py`.

`Sri_Lankan_Dry_Zone/Sri_Lankan_Dry_Zone.terrano`: 3 km map at 1024x1024, heights -3 to 158 m.

Generates: 21 river segments, 3 lakes, 515 swamp pools; 17 roads (A 0.0 km, B 1.8 km, C 10.0 km), 0 bridges; road widths B 5.25-5.25 m, C 2.5-3.5 m; 113,259 trees, shrubs and plants; 1,867 rocks (682 boulders).

Things to try:

- The inselbergs are soft circle masks (Primitive, Falloff) holding a raise and ridged noise: move one with its X / Y, or change Size (the flat core) and Falloff (the flanks).
- The tanks are circle masks lowering the ground a few metres; the Water node fills them. Drowned Trees comes before the Water node (Foliage keeps clear of earlier water only), so its dead trees stand in the tanks.
- Jeep Tracks: the C class has no Decal Material, so the tracks show the red laterite painted under them (C Terrain Material dz_red_earth) with tyre tracks over it; C Mud % turns the dips into rutted wallows painted with dz_muddy_track.
- Bridges are off: the tracks cross the river and villus on low causeways.
- Ground Cover: the dz_* materials are under Project in the Asset Browser. Select a layer and press Solo to see where it paints: villu grass on the tank shores, leaf litter under the forest, red earth patches on the open plains, rubble and granite on the inselbergs.
- File > Tree Editor: dz_palu, dz_weera, dz_burutha, dz_divul, dz_andara and dz_dead, plus Kumbuk, neem and golden shower from the Sri Lankan Lowlands set.
