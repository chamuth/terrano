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

Generates: 17 river segments, 8 lakes, 0 swamp pools; 135,350 trees, shrubs and plants; 30,146 rocks (6,483 boulders).

Things to try:

- Water comes before Foliage, so trees keep out of rivers and lakes (Water Clearance).
- Foliage > Treeline (Height %) and each tier's Treeline Effect shape the tree line.
- Foliage > Rocks: Min Slope, Cliff Reach and Clustering decide where boulders and stones pile up.
- Ground Cover layer 7 paints rocky dirt on the Erosion's talus debris (Erosion Map: Debris), layer 8 rock on cliffs by slope; layer 3's dry grass grows only on sun-facing slopes (Aspect).

## Coastal Highway

![Coastal Highway](Coastal_Highway/preview.png)

Hills that fall into the sea. A Water node sets the sea level, the main road network routes around the bays (Water Crossing Cost), and guardrails appear where the road runs above the drop to the shore. Ground cover paints a dirt shoreline with the Water filter.

`Coastal_Highway/Coastal_Highway.terrano`: 4 km map at 512x512, heights -58 to 380 m.

Generates: 6 river segments, 0 lakes, 0 swamp pools, sea at 94 m; 15 roads (A 18.3 km, B 4.5 km, C 2.1 km), 10 bridges; road widths A 7-9 m, B 4.75-6.25 m, C 2.5-3.5 m; 630,765 trees, shrubs and plants; 536,773 rocks (36,773 boulders); roadside: 413 guardrails, 667 poles, 36 curve signs, 26 junction lamps.

Things to try:

- Water > Sea Level decides the coastline; BeamNG gets a WaterPlane at that height.
- Road Network > Water Crossing Cost: lower it to let roads bridge across inlets.
- Roadside > Guardrail Min Drop controls how much drop earns a guardrail.

## Forest Rally Stage

![Forest Rally Stage](Forest_Rally_Stage/preview.png)

Twisty back roads and trails through dense, patchy woodland: a playground for rally stages. Few main roads, many B/C roads with steep grades, curve warning signs and wooden poles.

`Forest_Rally_Stage/Forest_Rally_Stage.terrano`: 3 km map at 512x512, heights -149 to 140 m.

Generates: 6 river segments, 0 lakes, 0 swamp pools; 26 roads (A 4.9 km, B 12.7 km, C 8.2 km), 8 bridges; road widths A 8-8.25 m, B 4.75-6.25 m, C 2.5-3.5 m; 229,115 trees, shrubs and plants; 6,922 rocks (796 boulders); roadside: 208 guardrails, 499 poles, 39 curve signs, 44 junction lamps.

Things to try:

- B and C roads have higher Max Grade % and low Straightness, so they twist and climb.
- Roadside > Curve Sign Warn Radius sets how tight a bend must be to get a sign.
- Foliage > Road Clearance keeps trees off the verges; lower it for a tighter tunnel of trees.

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

Generates: 15 river segments, 7 lakes, 174 swamp pools; 21 roads (A 18.2 km, B 7.0 km, C 4.5 km), 17 bridges; road widths A 7.25-8.75 m, B 5-6 m, C 2.5-3.5 m; 228,007 trees, shrubs and plants; 10,089 rocks (1,410 boulders); roadside: 1470 guardrails, 665 poles, 42 curve signs, 33 junction lamps.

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

Generates: 34 river segments, 4 lakes, 0 swamp pools; 24 roads (A 9.6 km, B 6.6 km, C 8.1 km), 3 bridges; road widths A 7.75-9 m, B 4.75-5.5 m, C 2.5-3.5 m; 160,605 trees, shrubs and plants; 4,091 rocks (714 boulders); 1 towns; 3 villages; 3 hamlets; 10 farmsteads; 1 industrial yards; 201 building lots (6 fuel stations and services); roadside: 230 guardrails, 432 poles, 42 curve signs, 40 junction lamps.

Things to try:

- Select Towns and change Pattern (Grid / Crossroads / Linear) or Radius: the roads follow.
- Swap the Houses slot for your own lot templates, prefabs or single models (Asset Browser > Lot Templates / Prefabs); that re-places the buildings without re-routing a road.
- Place Sites on a Settlement node to put a village exactly where you want it.
- Farmland is a Mask feature: the Fields ground cover paints crops only on the farms' fields.
- Look at it in the Real view, or File > Create BeamNG Level to drive through it.
