"""Build api/data/foods.csv from the Indian and USDA food datasets.

Usage: python scripts/build_food_db.py INDB.xlsx ifct2017_compositions.csv USDA_ZIP [USDA_ZIP ...]

Sources:
  INDB.xlsx  - Indian Nutrient Databank (Anuvaad, 2024), ~1,000 cooked dishes:
               https://github.com/lindsayjaacks/Indian-Nutrient-Databank-INDB-
  index.csv  - IFCT 2017 (NIN), 528 raw foods, from the @ifct2017/compositions npm package
  USDA_ZIP   - USDA FoodData Central CSV downloads (public domain), from
               https://fdc.nal.usda.gov/download-datasets : Foundation Foods and SR Legacy
All nutrient values in the output are per 100 g of edible portion.
"""
import csv
import io
import re
import sys
import zipfile

OUT = "api/data/foods.csv"
FIELDS = ["source", "code", "name", "aliases", "kcal", "protein", "carbs", "fat", "fiber",
          "serving_unit", "serving_g"]


def num(v):
    try:
        return round(float(v), 2)
    except (TypeError, ValueError):
        return 0.0


def indb_rows(path):
    import openpyxl  # only needed for INDB, keeps the USDA reader dependency-free

    ws = openpyxl.load_workbook(path, read_only=True).worksheets[0]
    rows = ws.iter_rows(values_only=True)
    header = next(rows)
    for r in rows:
        d = dict(zip(header, r))
        if not d["food_name"]:
            continue
        # INDB gives per-serving values but not the serving weight; recover grams from any non-zero ratio.
        serving_g = ""
        for per100, per_serving in (("energy_kcal", "unit_serving_energy_kcal"), ("carb_g", "unit_serving_carb_g"),
                                    ("protein_g", "unit_serving_protein_g"), ("fat_g", "unit_serving_fat_g")):
            if num(d[per100]) > 0 and num(d[per_serving]) > 0:
                serving_g = round(100 * float(d[per_serving]) / float(d[per100]))
                break
        name = d["food_name"].strip()
        # "Kidney bean curry (Rajmah curry)" -> name plus its Hindi alias
        aliases = "; ".join(m.strip() for m in re.findall(r"\(([^)]*)\)", name))
        yield {"source": "INDB", "code": d["food_code"], "name": name, "aliases": aliases,
               "kcal": num(d["energy_kcal"]), "protein": num(d["protein_g"]), "carbs": num(d["carb_g"]),
               "fat": num(d["fat_g"]), "fiber": num(d["fibre_g"]),
               "serving_unit": (d["servings_unit"] or "").strip(), "serving_g": serving_g}


def ifct_rows(path):
    with open(path, newline="", encoding="utf-8") as f:
        for d in csv.DictReader(f):
            # Local names look like "B. Biliti Bandhakopi; G. Nani kobi; H. Choote gobi"; drop the language prefixes.
            local = [re.sub(r"^[A-Z][a-z]*\.\s*", "", s).strip() for s in d["Local Name; lang"].split(";")]
            yield {"source": "IFCT", "code": d["Food Code; code"], "name": d["Food Name; name"].strip(),
                   "aliases": "; ".join(s for s in local if s),
                   "kcal": round(num(d["Energy; enerc"]) / 4.184, 1),  # IFCT energy is in kJ
                   "protein": num(d["Protein; protcnt"]), "carbs": num(d["Carbohydrate; choavldf"]),
                   "fat": num(d["Total Fat; fatce"]), "fiber": num(d["Dietary Fiber; fibtg"]),
                   "serving_unit": "", "serving_g": ""}


# FDC nutrient ids. Foundation foods often report only Atwater energy (2047 general, 2048 specific).
USDA_NUTRIENTS = {"1003": "protein", "1004": "fat", "1005": "carbs", "1079": "fiber"}
USDA_ENERGY = ("1008", "2047", "2048")
USDA_TYPES = {"foundation_food", "sr_legacy_food"}  # skips Foundation's lab sub-sample rows


def _zip_csv(zf, filename):
    member = next(n for n in zf.namelist() if n.split("/")[-1] == filename)
    return csv.DictReader(io.TextIOWrapper(zf.open(member), encoding="utf-8"))


def usda_rows(path):
    with zipfile.ZipFile(path) as zf:
        foods = {r["fdc_id"]: r["description"].strip() for r in _zip_csv(zf, "food.csv")
                 if r["data_type"] in USDA_TYPES}
        values = {fid: {} for fid in foods}
        for r in _zip_csv(zf, "food_nutrient.csv"):
            if r["fdc_id"] in values and r["amount"]:
                values[r["fdc_id"]][r["nutrient_id"]] = num(r["amount"])
    for fid, name in foods.items():
        v = values[fid]
        if "1003" not in v and "1005" not in v:  # no macros at all, useless here
            continue
        kcal = next((v[k] for k in USDA_ENERGY if k in v), None)
        row = {k: v.get(nid, 0.0) for nid, k in USDA_NUTRIENTS.items()}
        if kcal is None:
            kcal = round(row["protein"] * 4 + row["carbs"] * 4 + row["fat"] * 9, 1)
        yield {"source": "USDA", "code": fid, "name": name, "aliases": "", "kcal": kcal, **row,
               "serving_unit": "", "serving_g": ""}


if __name__ == "__main__":
    indb, ifct, *usda = sys.argv[1:]
    with open(OUT, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        n = 0
        for row in [*indb_rows(indb), *ifct_rows(ifct), *(r for z in usda for r in usda_rows(z))]:
            w.writerow(row)
            n += 1
    print(f"wrote {n} foods to {OUT}")
