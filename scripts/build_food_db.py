"""Build api/data/foods.csv from the Indian and USDA food datasets.

Usage: python scripts/build_food_db.py INDB.xlsx ifct2017_compositions.csv USDA_ZIP [USDA_ZIP ...]

Sources:
  INDB.xlsx  - Indian Nutrient Databank (Anuvaad, 2024), ~1,000 cooked dishes:
               https://github.com/lindsayjaacks/Indian-Nutrient-Databank-INDB-
  index.csv  - IFCT 2017 (NIN), 528 raw foods, from the @ifct2017/compositions npm package
  USDA_ZIP   - USDA FoodData Central CSV downloads (public domain), from
               https://fdc.nal.usda.gov/download-datasets : Foundation Foods and SR Legacy
All nutrient values in the output are per 100 g of edible portion.

Rows that would give badly wrong meal totals are dropped or fixed (see reject_reason):
  - INDB deep-fried dishes where the whole frying oil was counted (poori at 738 kcal/100 g,
    pakora at 675), and INDB rows whose energy doesn't match their own macros.
  - Dry, uncooked grains and pulses (raw dal, raw rice, dry pasta) and unprepared packet mixes:
    nobody eats them as such, and matching "dal" or "rice" to them triples the calories.
  - IFCT oils and ghee list 0 kcal; their energy is recomputed from fat.
"""
from collections import Counter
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
        foods, categories = {}, {}
        for r in _zip_csv(zf, "food.csv"):
            if r["data_type"] in USDA_TYPES:
                foods[r["fdc_id"]] = r["description"].strip()
                categories[r["fdc_id"]] = r["food_category_id"]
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
               "serving_unit": "", "serving_g": "", "category": categories[fid]}


def atwater(row):
    return 4 * row["protein"] + 4 * row["carbs"] + 9 * row["fat"]


def energy_mismatch(row):
    expected = atwater(row)
    return abs(row["kcal"] - expected) > max(40, 0.25 * max(row["kcal"], expected))


# Foods that really are mostly fat; anything else from INDB that is >70% fat by dry matter is a
# deep-fried recipe with all the frying oil counted in.
FATTY_FOODS = re.compile(r"\b(oil|ghee|butter|mayonnaise|dressing|tartare|pickle|achaa?r)\b", re.I)
# IFCT groups A (cereals, millets) and B (pulses) are dry grains, except these eaten as they are.
IFCT_DRY_KEEP = {"Rice puffed", "Maize, tender, local", "Maize, tender, sweet"}
USDA_GRAIN_LEGUME_CATEGORIES = {"16", "20"}
DRY = re.compile(r"\b(raw|dry|uncooked)\b", re.I)
UNPREPARED = re.compile(r"\b(unprepared|uncooked|dry mix)\b", re.I)  # packet mixes, eaten only once made up


# Everyday names that the source tables don't use, so search finds the right entry for them.
EXTRA_ALIASES = {
    ("INDB", "ASC096"): "roti; chapati; chapathi; phulka; fulka; wheat roti; tawa roti",
    ("INDB", "ASC097"): "paratha; parantha; plain paratha",
    ("INDB", "ASC098"): "aloo paratha; aloo parantha; potato paratha",
    ("INDB", "BFP144"): "khichdi; khichri; khichadi; dal khichdi; moong dal khichdi",
    ("INDB", "ASC155"): "dal; daal; dal tadka; dal tarka; dal fry; yellow dal; toor dal; tur dal; arhar dal; "
                        "tuvar dal; plain dal; lentil curry",
    ("INDB", "ASC001"): "chai; tea; masala chai; milk tea; tea with milk; adrak chai; cutting chai",
    ("INDB", "ASC002"): "coffee; milk coffee; coffee with milk; filter coffee",
    ("INDB", "ASC113"): "rice; white rice; plain rice; steamed rice; cooked rice; chawal; bhaat",
    ("INDB", "ASC162"): "chole; chhole; chana masala; chole masala; chickpea curry; kabuli chana",
    ("INDB", "ASC165"): "rajma; rajma masala; rajma curry",
    ("INDB", "ASC222"): "paneer butter masala; paneer makhani; butter paneer",
    ("INDB", "BFP239"): "aloo sabzi; aloo sabji; aloo curry; potato sabzi",
    ("INDB", "ASC059"): "egg bhurji; anda bhurji; scrambled eggs",
    ("INDB", "ASC022"): "chaas; chhaas; chhachh; masala chaas; buttermilk",
    ("IFCT", "L002"): "milk; cow milk; whole milk; doodh",
    ("USDA", "171284"): "curd; dahi; plain curd; yogurt; yoghurt",
    ("USDA", "172185"): "omelette; omelet; plain omelette; masala omelette; egg omelette",
    ("USDA", "171890"): "black coffee",
    ("USDA", "174924"): "bread; white bread; bread slice",
    ("USDA", "171477"): "chicken breast; grilled chicken breast; roasted chicken breast; boneless chicken breast",
    ("USDA", "172688"): "brown bread; whole wheat bread; atta bread",
}


def add_aliases(row):
    extra = EXTRA_ALIASES.get((row["source"], row["code"]))
    if extra:
        row["aliases"] = "; ".join(a for a in (row["aliases"], extra) if a)
    return row


def reject_reason(row):
    """Why a row would give wrong meal totals, or None to keep it. May fix the row's energy in place."""
    if row["source"] == "INDB":
        if energy_mismatch(row):
            return "INDB: energy doesn't match its own macros"
        dry_matter = row["protein"] + row["carbs"] + row["fat"]
        if row["fat"] > 20 and row["fat"] > 0.7 * dry_matter and not FATTY_FOODS.search(row["name"]):
            return "INDB: deep-fried recipe counts all the frying oil"
    elif row["source"] == "IFCT":
        if row["code"][0] in "AB" and row["name"] not in IFCT_DRY_KEEP:
            return "IFCT: dry grain or pulse"
        if row["kcal"] == 0 or energy_mismatch(row):  # oils and ghee list 0 kcal
            row["kcal"] = round(atwater(row), 1)
    elif row["source"] == "USDA":
        if (row["category"] in USDA_GRAIN_LEGUME_CATEGORIES and DRY.search(row["name"]) and row["kcal"] > 250
                and "peanut" not in row["name"].lower()):
            return "USDA: dry grain or pulse"
        if UNPREPARED.search(row["name"]) and not re.search(r"\bprepared\b", row["name"], re.I):
            return "USDA: dry packet mix, not as eaten"
    return None


if __name__ == "__main__":
    indb, ifct, *usda = sys.argv[1:]
    dropped = Counter()
    examples = {}
    with open(OUT, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        n = 0
        aliased = set()
        for row in [*indb_rows(indb), *ifct_rows(ifct), *(r for z in usda for r in usda_rows(z))]:
            reason = reject_reason(row)
            if reason:
                dropped[reason] += 1
                examples.setdefault(reason, []).append(row["name"])
                continue
            w.writerow(add_aliases(row))
            aliased.add((row["source"], row["code"]))
            n += 1
    missing = set(EXTRA_ALIASES) - aliased
    if missing and usda:
        sys.exit(f"EXTRA_ALIASES point at foods that aren't in the output: {sorted(missing)}")
    print(f"wrote {n} foods to {OUT}")
    for reason, count in dropped.most_common():
        print(f"  dropped {count:4d}  {reason}  e.g. {'; '.join(examples[reason][:4])}")
