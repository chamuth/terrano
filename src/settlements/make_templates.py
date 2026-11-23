"""
Writes the built-in American rural lot templates (east_coast_usa content) into templates/, with their
footprints measured from the models (so lot placement doesn't need the asset library).

    python -m src.settlements.make_templates      # from the repo root; needs a BeamNG install

Fronts were read off renders of each model from its four sides (the door / porch / shop front side) and
the fuel station layout from east_coast_usa's own placement of the gas station parts.
"""
import json
import os
import sys

B = "/levels/east_coast_usa/art/shapes/buildings/"
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates")


def single(name, shape, front, roles, driveway=None, material="", margin=2.0):
    d = {"name": name, "roles": roles, "objects": [{"shape": B + shape, "pos": [0, 0, 0], "front": front}],
         "pad": {"margin": margin}}
    if material:
        d["pad"]["terrain_material"] = material
    if driveway:
        d["driveways"] = driveway
    return d


def templates():
    T = []
    # Houses: entry facing +y (stairs and door) or -y (porch)
    for k, front in (("01_a", "+y"), ("02_a", "+y"), ("03_a", "+y"), ("04_a", "+y")):
        T.append(single(f"us_house_{k[:2]}", f"eca_bld_house_{k}.dae", front, ["house"],
                        driveway=[{"x": "right", "width": 3.0}]))
    for k in "abcde":
        T.append(single(f"us_house_narrow_{k}", f"eca_bld_house_05_{k}.dae", "-y", ["house"],
                        driveway=[{"x": "right", "width": 3.0}]))
    T.append(single("us_house_small_01", "eca_bld_house_sml_01.dae", "-y", ["house", "farm"],
                    driveway=[{"x": "right", "width": 3.0}]))
    T.append(single("us_house_small_02", "eca_bld_house_sml_02.dae", "+y", ["house", "farm"],
                    driveway=[{"x": "right", "width": 3.0}]))
    # Town centre: shop fronts on -y
    for k in "abcdef":
        T.append(single(f"us_shop_{k}", f"eca_bld_shop_town_{k}.dae", "-y", ["core"], margin=1.0))
    T.append(single("us_grocery_store", "eca_bld_grocerystore.dae", "-y", ["core"], material="Asphalt",
                    driveway=[{"x": 0, "width": 6.0}], margin=4.0))
    T.append(single("us_church", "eca_bld_church_a.dae", "-y", ["landmark", "core"], margin=4.0))
    T.append(single("us_inn", "eca_bld_inn.DAE", "-y", ["service", "core"], margin=3.0,
                    driveway=[{"x": "right", "width": 4.0}]))
    # Edge of town / industry
    T.append(single("us_auto_repair", "eca_gastation_auto_repair.DAE", "-y", ["edge", "service"],
                    material="Asphalt", driveway=[{"x": 0, "width": 7.0}], margin=4.0))
    T.append(single("us_warehouse", "eca_bld_warehouse_02_a.dae", "-y", ["edge", "industrial"], material="Asphalt",
                    driveway=[{"x": "left", "width": 6.0}], margin=5.0))
    T.append(single("us_barn", "eca_classic_dealership_barn.dae", "-y", ["farm", "barn"], material="Dirt",
                    driveway=[{"x": 0, "width": 4.0}], margin=3.0))
    # Fuel station as east_coast_usa arranges it: kerb strip with the price sign along the street, the pump
    # canopy across the forecourt, the store at the back facing the pumps (lot frame: +y = street)
    T.append({"name": "us_fuel_station", "roles": ["fuel"],
              "objects": [
                  {"shape": B + "eca_gastation_concretebase.DAE", "pos": [0.0, 0.0, 0.0], "yaw": 180},
                  {"shape": B + "eca_gastation_pricedisplay.DAE", "pos": [3.76, 0.23, 0.0], "yaw": 88, "scale": 1.2},
                  {"shape": B + "eca_gastation_pumps.DAE", "pos": [3.9, -12.96, 0.0], "yaw": -91},
                  {"shape": B + "eca_gastation_store.DAE", "pos": [10.26, -33.2, 0.0], "yaw": 179.5}],
              "pad": {"margin": 4.0, "terrain_material": "Asphalt"},
              "driveways": [{"x": -11.0, "width": 7.0}, {"x": 12.0, "width": 7.0}]})
    # Farmstead yard: farmhouse, barn, shed, greenhouse and fuel tank around a dirt yard
    T.append({"name": "us_farmstead", "roles": ["farm"],
              "objects": [
                  {"shape": B + "eca_bld_house_01_a.dae", "pos": [-15.0, 0.0, 0.0], "front": "+y"},
                  {"shape": B + "eca_classic_dealership_barn.dae", "pos": [12.0, -21.0, 0.0], "front": "-y"},
                  {"shape": B + "eca_bld_fv_storage.DAE", "pos": [-2.0, -20.0, 0.0], "front": "+y"},
                  {"shape": B + "eca_bld_greenhouse.DAE", "pos": [-17.0, -19.0, 0.0], "yaw": 90},
                  {"shape": B + "eca_gas_tank.DAE", "pos": [4.0, -27.0, 0.0], "yaw": 0}],
              "pad": {"margin": 4.0, "terrain_material": "Dirt"},
              "driveways": [{"x": 0.0, "width": 4.0}]})
    return T


def main():
    sys.path.insert(0, os.getcwd())
    from src.assets.catalog import AssetCatalog
    from src.assets.install import find_install, find_user_folder
    from src.settlements.lots import template_from_dict, footprint
    cat = AssetCatalog.from_folders(find_install(), find_user_folder(), None).scan()
    os.makedirs(OUT, exist_ok=True)
    for t in templates():
        t["footprint"] = [round(float(v), 2) for v in footprint(template_from_dict(t), cat)]
        with open(os.path.join(OUT, t["name"] + ".lot.json"), "w", encoding="utf-8") as f:
            json.dump(t, f, indent=1)
    print(f"{len(templates())} templates written to {OUT}")


if __name__ == "__main__":
    main()
