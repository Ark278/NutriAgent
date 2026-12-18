"""Retrieval-based meal nutrition.

The LLM only splits the meal into foods and picks the matching database entry.
Nutrient values come from real food data (INDB / IFCT 2017 bundled in data/foods.csv,
USDA FoodData Central as fallback) and the totals are computed here in Python.
"""
import csv
import json
import math
import os
import re
import urllib.parse
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache

DATA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "foods.csv")
NUTRIENTS = ("calories", "protein", "carbs", "fat", "fiber")
LOCAL_CANDIDATES = 6
USDA_CANDIDATES = 4
USDA_THRESHOLD = 0.85  # below this local match score (not a near-exact name match), also ask USDA
SOURCE_LABELS = {"INDB": "INDB, cooked dish", "IFCT": "IFCT, raw ingredient", "USDA": "USDA"}
FDC_SEARCH_URL = "https://api.nal.usda.gov/fdc/v1/foods/search"
# FoodData Central nutrient numbers -> our keys (values are per 100 g for Foundation / SR Legacy foods)
FDC_NUTRIENTS = {"208": "calories", "203": "protein", "205": "carbs", "204": "fat", "291": "fiber"}


# ── Local food index (character trigram TF-IDF, tolerant of spelling variants) ──
def _normalize(text):
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _trigrams(text):
    t = f" {_normalize(text)} "
    return Counter(t[i:i + 3] for i in range(len(t) - 2))


def _name_variants(food):
    """'Chapati/Roti' -> chapati, roti; 'Kidney bean curry (Rajmah curry)' -> both names;
    'Milk, whole, Cow' -> also plain 'milk'."""
    base = re.sub(r"\([^)]*\)", " ", food["name"])
    variants = [base, base.split(",")[0], *food["aliases"].split(";")]
    for v in list(variants):
        variants += v.split("/")
    return {_normalize(v) for v in variants if _normalize(v)}


def _load_index():
    with open(DATA_PATH, newline="", encoding="utf-8") as f:
        foods = list(csv.DictReader(f))
    for food in foods:
        food["per100"] = {"calories": float(food["kcal"]), "protein": float(food["protein"]),
                          "carbs": float(food["carbs"]), "fat": float(food["fat"]),
                          "fiber": float(food["fiber"])}
    variants = [(i, _trigrams(v)) for i, food in enumerate(foods) for v in _name_variants(food)]
    df = Counter(g for _, grams in variants for g in grams)
    idf = {g: math.log(len(variants) / n) + 1 for g, n in df.items()}

    def weigh(grams):
        vec = {g: c * idf.get(g, 1.0) for g, c in grams.items()}
        norm = math.sqrt(sum(w * w for w in vec.values())) or 1.0
        return {g: w / norm for g, w in vec.items()}

    return foods, [(i, weigh(grams)) for i, grams in variants], weigh


FOODS, VARIANT_VECTORS, _weigh = _load_index()


def search_local(query, k=LOCAL_CANDIDATES):
    """Return up to k (score, food) pairs, best first. Score is cosine similarity in [0, 1]."""
    q = _weigh(_trigrams(query))
    best = {}
    for i, vec in VARIANT_VECTORS:
        score = sum(w * vec.get(g, 0.0) for g, w in q.items())
        if score > best.get(i, 0.0):
            best[i] = score
    top = sorted(best.items(), key=lambda kv: kv[1], reverse=True)[:k]
    return [(round(score, 3), FOODS[i]) for i, score in top]


# ── USDA FoodData Central ──
@lru_cache(maxsize=512)
def _usda_search_cached(query, api_key):
    params = urllib.parse.urlencode({"query": query, "dataType": "Foundation,SR Legacy",
                                     "pageSize": USDA_CANDIDATES, "api_key": api_key})
    with urllib.request.urlopen(f"{FDC_SEARCH_URL}?{params}", timeout=6) as resp:
        data = json.load(resp)
    results = []
    for item in data.get("foods", []):
        per100 = dict.fromkeys(NUTRIENTS, 0.0)
        for n in item.get("foodNutrients", []):
            key = FDC_NUTRIENTS.get(str(n.get("nutrientNumber")))
            if key and n.get("unitName", "").upper() in ("G", "KCAL"):
                per100[key] = float(n.get("value") or 0)
        if not per100["calories"]:  # some Foundation foods only report Atwater energy; derive it
            per100["calories"] = per100["protein"] * 4 + per100["carbs"] * 4 + per100["fat"] * 9
        results.append({"source": "USDA", "code": str(item.get("fdcId")),
                        "name": item.get("description", ""), "per100": per100,
                        "serving_unit": "", "serving_g": ""})
    return tuple(results)


def search_usda(query, api_key):
    try:
        return list(_usda_search_cached(query.lower().strip(), api_key))
    except Exception as e:  # network / quota errors must not break meal analysis
        print(f"USDA lookup failed for {query!r}: {e}")
        return []


# ── LLM helpers ──
def _parse_json(text):
    starts = [i for i in (text.find("["), text.find("{")) if i != -1]
    if not starts:
        raise ValueError(f"No JSON in model output: {text[:200]!r}")
    value, _ = json.JSONDecoder().raw_decode(text[min(starts):])
    return value


PARSE_PROMPT = """Split this meal into the individual foods that were eaten.
For each food give: its name in English (keep Indian dish names such as "dal tadka" or "roti"), the quantity, the unit, your best estimate of the total weight in grams, and 1 to 3 other names the food is commonly listed under in a nutrition database (for example "white rice" -> "boiled rice", "chawal"; "chole" -> "chickpea curry"; "curd" -> "yogurt"). Put the plain international English name first.
Reference weights: 1 roti or chapati = 40 g, 1 katori = 150 g, 1 bowl = 250 g, 1 plate of rice = 200 g, 1 cup or glass = 200 g, 1 tablespoon = 15 g, 1 teaspoon = 5 g, 1 slice of bread = 30 g, 1 egg = 50 g, 1 idli = 40 g, 1 dosa = 100 g.
If no quantity is given, assume one standard serving.

Meal: {meal}

Return ONLY a JSON array and nothing else, for example:
[{{"food": "roti", "quantity": 2, "unit": "piece", "grams": 80, "other_names": ["chapati", "phulka"]}}, {{"food": "dal tadka", "quantity": 1, "unit": "katori", "grams": 150, "other_names": ["lentil curry", "arhar dal"]}}]
"""

PICK_PROMPT = """Match each food that was eaten to the best entry from the food database.
An entry matches only if it is the same food prepared the same way. A cooked dish must never match a raw ingredient (for example "dal tadka" must not match raw "Red gram, dal", and "white rice" must not match "Rice, raw, milled").
Prefer an INDB or IFCT entry when it is as good as a USDA one.

{items}

Return ONLY a JSON object mapping each item number to the letter of the matching entry, or "none" if no entry matches, for example:
{{"1": "a", "2": "none"}}
"""

ESTIMATE_PROMPT = """Estimate the nutrients per 100 g for each of these foods: {foods}.

Return ONLY a JSON array with one object per food, in the same order, for example:
[{{"food": "roti", "calories": 0, "protein": 0, "carbs": 0, "fat": 0, "fiber": 0}}]
"""

ANALYSIS_PROMPT = """Meal: {meal}
Totals: {calories} kcal, {protein} g protein, {carbs} g carbs, {fat} g fat, {fiber} g fiber.

Write ONE short sentence describing the nutritional quality of this meal. Output only the sentence.
"""


def parse_meal(meal, generate):
    items = _parse_json(generate(PARSE_PROMPT.format(meal=meal)))
    if isinstance(items, dict):
        items = [items]
    parsed = []
    for it in items:
        if not isinstance(it, dict) or not str(it.get("food", "")).strip():
            continue
        try:
            grams = float(it.get("grams") or 0)
            quantity = float(it.get("quantity") or 1)
        except (TypeError, ValueError):
            grams, quantity = 0.0, 1.0
        other = it.get("other_names")
        parsed.append({"food": str(it["food"]).strip(), "quantity": quantity,
                       "unit": str(it.get("unit") or "serving").strip(), "grams": grams,
                       "other_names": [str(o) for o in other][:3] if isinstance(other, list) else []})
    if not parsed:
        raise ValueError("Couldn't identify any foods in the meal")
    return parsed


def find_candidates(item, usda_key):
    best = {}  # food code -> (score, food), best score across the food name and its other names
    for query in [item["food"], *item["other_names"]]:
        for score, food in search_local(query):
            if score > best.get(food["code"], (0.0,))[0]:
                best[food["code"]] = (score, food)
    local = sorted(best.values(), key=lambda sf: sf[0], reverse=True)[:LOCAL_CANDIDATES]
    candidates = [food for _, food in local]
    if not local or local[0][0] < USDA_THRESHOLD:
        seen = set()
        for query in [item["food"], *item["other_names"][:1]]:  # e.g. "curd" and "yogurt"
            for food in search_usda(query, usda_key):
                if food["code"] not in seen:
                    seen.add(food["code"])
                    candidates.append(food)
    return candidates[:10]


def pick_matches(items, candidates, generate):
    letters = "abcdefghij"
    blocks = []
    for n, (item, cands) in enumerate(zip(items, candidates), 1):
        lines = [f'{n}. "{item["food"]}" ({item["quantity"]:g} {item["unit"]})']
        lines += [f"   {letters[j]}) {c['name']} [{SOURCE_LABELS[c['source']]}]" for j, c in enumerate(cands)]
        blocks.append("\n".join(lines))
    choice = _parse_json(generate(PICK_PROMPT.format(items="\n\n".join(blocks))))
    matches = []
    for n, cands in enumerate(candidates, 1):
        letter = str(choice.get(str(n), "none")).strip().lower().rstrip(")") if isinstance(choice, dict) else "none"
        idx = letters.find(letter) if len(letter) == 1 else -1
        matches.append(cands[idx] if 0 <= idx < len(cands) else None)
    return matches


def estimate_unmatched(items, generate):
    """Fallback for foods with no database match: per-100 g estimates from the LLM, flagged as such."""
    try:
        rows = _parse_json(generate(ESTIMATE_PROMPT.format(foods=json.dumps([i["food"] for i in items]))))
    except Exception as e:
        print(f"Estimate failed: {e}")
        rows = []
    estimates = []
    for n, item in enumerate(items):
        row = rows[n] if isinstance(rows, list) and n < len(rows) and isinstance(rows[n], dict) else {}
        per100 = {}
        for k in NUTRIENTS:
            try:
                per100[k] = float(row.get(k) or 0)
            except (TypeError, ValueError):
                per100[k] = 0.0
        estimates.append({"source": "AI estimate", "code": "", "name": item["food"], "per100": per100,
                          "serving_unit": "", "serving_g": ""})
    return estimates


def portion_grams(item, food):
    """Use the database's own serving weight when the user's unit is that serving (e.g. 2 'chapati')."""
    unit = _normalize(item["unit"]).rstrip("s")
    if food.get("serving_g") and unit and unit == _normalize(food["serving_unit"]).rstrip("s"):
        return item["quantity"] * float(food["serving_g"])
    return item["grams"]


def analyze(meal, generate, usda_key="DEMO_KEY"):
    """Return totals, a per-item breakdown with sources, and a one-line analysis.

    generate(prompt) -> str is the LLM call.
    """
    items = parse_meal(meal, generate)
    with ThreadPoolExecutor(max_workers=4) as pool:
        candidates = list(pool.map(lambda it: find_candidates(it, usda_key), items))
    matches = pick_matches(items, candidates, generate)

    unmatched = [i for i, m in enumerate(matches) if m is None]
    if unmatched:
        for i, est in zip(unmatched, estimate_unmatched([items[i] for i in unmatched], generate)):
            matches[i] = est

    totals = dict.fromkeys(NUTRIENTS, 0.0)
    breakdown = []
    for item, food in zip(items, matches):
        grams = portion_grams(item, food)
        values = {k: food["per100"][k] * grams / 100 for k in NUTRIENTS}
        for k in NUTRIENTS:
            totals[k] += values[k]
        breakdown.append({"food": item["food"], "quantity": item["quantity"], "unit": item["unit"],
                          "grams": round(grams), "match": food["name"], "source": food["source"],
                          "estimated": food["source"] == "AI estimate",
                          **{k: round(v, 1) for k, v in values.items()}})

    result = {k: round(v, 1) for k, v in totals.items()}
    result["calories"] = round(totals["calories"])
    try:
        sentence = generate(ANALYSIS_PROMPT.format(meal=meal, **result)).strip().splitlines()
        result["analysis"] = sentence[0].strip() if sentence else ""
    except Exception as e:
        print(f"Analysis sentence failed: {e}")
        result["analysis"] = ""
    result["meal"] = meal
    result["items"] = breakdown
    return result
