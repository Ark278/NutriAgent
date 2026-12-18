"""Retrieval-based meal nutrition.

Granite only reads the meal (foods, portions, other names) and picks the matching database
entry. Nutrient values come from data/foods.csv (INDB and IFCT 2017 for Indian foods, USDA
SR Legacy for the rest, cleaned by scripts/build_food_db.py) and the totals are computed here
in Python. Every step that depends on Granite has a fallback, so an answer Granite garbles
becomes a flagged estimate instead of a silently wrong number.
"""
import csv
import json
import math
import os
import re
from collections import Counter, defaultdict

DATA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "foods.csv")
NUTRIENTS = ("calories", "protein", "carbs", "fat", "fiber")
INDIAN_SOURCES = ("INDB", "IFCT")
INDIAN_CANDIDATES = 6
USDA_CANDIDATES = 4
INDIAN_BONUS = 0.05     # rank Indian entries first when they match about as well
AUTO_PICK_SCORE = 0.85  # when Granite's pick can't be read, a near-exact name match is still trusted
MAX_KCAL_RATIO = 4      # a match this far from Granite's own rough calorie guess is probably the wrong food
MAX_GRAMS = 3000
SOURCE_LABELS = {"INDB": "INDB, cooked dish", "IFCT": "IFCT, raw ingredient", "USDA": "USDA"}

# Grams per unit. Count units ("3 roti", "2 idli") use the dish's own INDB serving weight instead.
WEIGHT_UNITS = {"g": 1, "gm": 1, "gram": 1, "gms": 1, "grams": 1, "ml": 1, "kg": 1000, "l": 1000,
                "litre": 1000, "liter": 1000}
HOUSEHOLD_UNITS = {"katori": 150, "bowl": 250, "cup": 200, "glass": 250, "tablespoon": 15, "tbsp": 15,
                   "teaspoon": 5, "tsp": 5}
COUNT_UNITS = {"", "piece", "pc", "pcs", "no", "nos", "number", "whole", "item", "serving", "portion",
               "small", "medium", "large"}
VESSEL_UNIT = re.compile(r"bowl|cup|glass|plate|dish|spoon|jar|katori|mould|case|pint")


# ── Local food index (character trigram TF-IDF, tolerant of spelling variants) ──
def _normalize(text):
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _trigrams(text):
    t = f" {_normalize(text)} "
    return Counter(t[i:i + 3] for i in range(len(t) - 2))


SHORT_NAME_WEIGHT = 0.95  # "Bread, wheat" matching on just "bread" ranks below an entry aliased "bread"


def _slash_variants(text):
    """Spell out slashes. Usually the slash swaps one word: 'Jeera baghar/tadka' -> jeera baghar,
    jeera tadka. A capital right after a lowercase word starts a new name instead:
    'Dahi vadas/Dahi bhalla' -> dahi vadas, dahi bhalla."""
    phrases = [[]]
    for word in re.sub(r"\s*/\s+|\s+/\s*", " / ", text).split():
        if word == "/":
            phrases.append([])
            continue
        parts = word.split("/")
        token = parts[0]
        for part in parts[1:]:
            if token.split("/")[-1][:1].islower() and part[:1].isupper():
                phrases[-1].append(token)
                phrases.append([])
                token = part
            else:
                token += "/" + part
        phrases[-1].append(token)
    out = []
    for phrase in phrases:
        combos = [[]]
        for word in phrase:
            combos = [c + [w] for c in combos for w in word.split("/") if w][:8]
        out += [" ".join(c) for c in combos if c]
    return out


def _name_variants(food):
    """(name, weight) pairs, full name first. 'Chapati/Roti' -> chapati, roti; 'Kidney bean curry
    (Rajmah curry)' -> both names; 'Milk, whole, Cow' -> also plain 'milk', slightly down-weighted."""
    base = re.sub(r"\([^)]*\)", " ", food["name"])
    variants = {_normalize(base): 1.0}
    for text, weight in [(base, 1.0), (base.split(",")[0], SHORT_NAME_WEIGHT),
                         *((a, 1.0) for a in food["aliases"].split(";"))]:
        for part in _slash_variants(text):
            v = _normalize(part)
            if v and weight > variants.get(v, 0.0):
                variants[v] = weight
    return list(variants.items())


def _load_index():
    with open(DATA_PATH, newline="", encoding="utf-8") as f:
        foods = list(csv.DictReader(f))
    for food in foods:
        food["per100"] = {"calories": float(food["kcal"]), "protein": float(food["protein"]),
                          "carbs": float(food["carbs"]), "fat": float(food["fat"]),
                          "fiber": float(food["fiber"])}
    variants = [(i, j == 0, weight, _trigrams(v))
                for i, food in enumerate(foods) for j, (v, weight) in enumerate(_name_variants(food))]
    df = Counter(g for *_, grams in variants for g in grams)
    idf = {g: math.log(len(variants) / n) + 1 for g, n in df.items()}

    def weigh(grams):
        vec = {g: c * idf.get(g, 1.0) for g, c in grams.items()}
        norm = math.sqrt(sum(w * w for w in vec.values())) or 1.0
        return {g: w / norm for g, w in vec.items()}

    postings = defaultdict(list)  # trigram -> [(variant, food index, weight)], so a search only touches overlapping names
    for v, (i, _, variant_weight, grams) in enumerate(variants):
        for g, w in weigh(grams).items():
            postings[g].append((v, i, w * variant_weight))
    full_names = {v for v, (_, is_full, *_) in enumerate(variants) if is_full}
    return foods, postings, full_names, weigh


FOODS, POSTINGS, FULL_NAMES, _weigh = _load_index()


def search_local(query, k=INDIAN_CANDIDATES, sources=("INDB", "IFCT", "USDA")):
    """Return up to k (score, food) pairs from the given sources, best first.
    Score is cosine similarity in [0, 1] against the food's best-matching name."""
    scores = defaultdict(float)  # name variant -> cosine
    owner = {}
    for g, w in _weigh(_trigrams(query)).items():
        for v, i, vw in POSTINGS.get(g, ()):
            scores[v] += w * vw
            owner[v] = i
    best, full = {}, {}
    for v, score in scores.items():
        i = owner[v]
        if FOODS[i]["source"] not in sources:
            continue
        best[i] = max(best.get(i, 0.0), score)
        if v in FULL_NAMES:
            full[i] = score
    # Many entries tie on a short name ("Milk, ..." all match "milk"); the full-name score breaks the tie.
    top = sorted(best, key=lambda i: best[i] + 0.1 * full.get(i, 0.0), reverse=True)[:k]
    return [(round(best[i], 3), FOODS[i]) for i in top]


# ── Reading Granite's answers ──
def _parse_json(text):
    starts = [i for i in (text.find("["), text.find("{")) if i != -1]
    if not starts:
        raise ValueError(f"No JSON in model output: {text[:200]!r}")
    value, _ = json.JSONDecoder().raw_decode(text[min(starts):])
    return value


def _as_list(value):
    """Granite sometimes wraps the list ({"foods": [...]}) or returns a single object."""
    if isinstance(value, dict):
        lists = [v for v in value.values() if isinstance(v, list)]
        return lists[0] if lists else [value]
    return value if isinstance(value, list) else []


FRACTIONS = {"½": ".5", "¼": ".25", "¾": ".75"}


def _number(value, default=0.0):
    """150, "150", "150 g", "1/2", "1½" -> float; anything else -> default."""
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) and value >= 0 else default
    text = str(value or "")
    for k, v in FRACTIONS.items():
        text = text.replace(k, v)
    m = re.search(r"(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)|\d*\.?\d+", text)
    if not m:
        return default
    if m.group(1):
        return float(m.group(1)) / float(m.group(2)) if float(m.group(2)) else default
    return float(m.group(0))


def _singular_word(word):
    if word in WEIGHT_UNITS or word.endswith("ss") or len(word) <= 3:
        return word
    if word.endswith(("sses", "shes", "ches", "xes")):
        return word[:-2]
    return word[:-1] if word.endswith("s") else word


def _singular(text):
    """'3 Rotis' -> '3 roti', 'glasses' -> 'glass', 'slices' -> 'slice'; weights like 'gms' stay."""
    return " ".join(_singular_word(w) for w in _normalize(text).split())


# ── Prompts ──
PARSE_PROMPT = """You turn a meal description into a list of foods for a nutrition database lookup.

For each food that was eaten give:
- "food": its name in English; keep Indian dish names such as "dal tadka" or "aloo paratha"
- "quantity" and "unit": as the person said them; if no amount is given, quantity 1 and unit "serving"
- "grams": your estimate of the total weight eaten
- "kcal": your rough estimate of the total calories in that amount
- "other_names": 1 to 3 other names the food is listed under in nutrition tables, plain English name first

Typical weights: 1 roti or chapati = 35 g, 1 katori = 150 g, 1 bowl = 250 g, 1 cup = 200 g, 1 glass = 250 g, 1 tablespoon = 15 g, 1 teaspoon = 5 g, 1 slice of bread = 30 g, 1 egg = 50 g, 1 idli = 40 g.

Example meal: a plate of poha, 2 boiled eggs and black coffee
Example answer:
[{{"food": "poha", "quantity": 1, "unit": "plate", "grams": 200, "kcal": 300, "other_names": ["flattened rice", "aval"]}},
 {{"food": "boiled egg", "quantity": 2, "unit": "piece", "grams": 100, "kcal": 155, "other_names": ["egg, hard-boiled"]}},
 {{"food": "black coffee", "quantity": 1, "unit": "cup", "grams": 200, "kcal": 5, "other_names": ["coffee, brewed"]}}]

Meal: {meal}
Answer with ONLY the JSON array:
"""

PICK_PROMPT = """For each food that was eaten, choose the database entry that is the same food prepared the same way.
- A cooked dish must not match a raw ingredient or a different dish. Check the kcal per 100 g: cooked dal is about 50 to 150, raw dal is over 300.
- Prefer an INDB or IFCT entry when it is as good as a USDA one.
- Answer "none" when no entry is the same food.

Example:
1. "boiled egg" (2 piece)
   a) Egg, whole, cooked, hard-boiled [USDA, 155 kcal/100 g]
   b) Egg curry [INDB, cooked dish, 150 kcal/100 g]
2. "black coffee" (1 cup)
   a) Cold coffee [INDB, cooked dish, 120 kcal/100 g]
Answer: {{"1": "a", "2": "none"}}

Foods:
{items}

Answer with ONLY the JSON object:
"""

ESTIMATE_PROMPT = """Estimate the nutrition of each of these portions:
{portions}

Answer with ONLY a JSON array with one object per portion, in the same order, numbers only, for example:
[{{"food": "upma", "calories": 250, "protein": 6, "carbs": 38, "fat": 8, "fiber": 3}}]
"""

ANALYSIS_PROMPT = """Meal: {meal}
Totals: {calories} kcal, {protein} g protein, {carbs} g carbs, {fat} g fat, {fiber} g fiber.

Write ONE short sentence describing the nutritional quality of this meal. Output only the sentence.
"""


def _ask(generate, step, prompt):
    raw = generate(prompt)
    print(f"[analyze-meal] {step}: {raw[:800]!r}")  # visible in Vercel logs when a result looks wrong
    return raw


# ── Pipeline steps ──
def parse_meal(meal, generate):
    items = []
    for it in _as_list(_parse_json(_ask(generate, "parse", PARSE_PROMPT.format(meal=meal)))):
        if not isinstance(it, dict):
            continue
        food = str(it.get("food") or it.get("name") or "").strip()
        if not food:
            continue
        other = it.get("other_names") or []
        if isinstance(other, str):
            other = other.split(",")
        items.append({"food": food, "quantity": _number(it.get("quantity"), 1.0) or 1.0,
                      "unit": str(it.get("unit") or "").strip(), "grams": _number(it.get("grams")),
                      "kcal": _number(it.get("kcal")),
                      "other_names": [str(o).strip() for o in other if str(o).strip()][:3]})
    if not items:
        raise ValueError("Couldn't identify any foods in the meal")
    return items


def find_candidates(item):
    """(score, food) pairs: the best Indian and the best USDA entries for the food's name and its
    other names, ranked together with a small preference for Indian data."""
    ranked = []
    for sources, k, bonus in ((INDIAN_SOURCES, INDIAN_CANDIDATES, INDIAN_BONUS), (("USDA",), USDA_CANDIDATES, 0.0)):
        best = {}  # (source, code) -> (score, food)
        for query in [item["food"], *item["other_names"]]:
            for score, food in search_local(query, k, sources):
                key = (food["source"], food["code"])
                if score > best.get(key, (0.0,))[0]:
                    best[key] = (score, food)
        top = sorted(best.values(), key=lambda sf: sf[0], reverse=True)[:k]
        ranked += [(score + bonus, score, food) for score, food in top]
    ranked.sort(key=lambda r: r[0], reverse=True)
    return [(score, food) for _, score, food in ranked]


LETTERS = "abcdefghij"
NONE_ANSWER = re.compile(r"^\W*(none|null|no match|nothing|n/?a)?\W*$", re.I)


NO_ANSWER = object()


def _answer_for(choice, n, item):
    """Granite's answer for item n, whether keyed "1", "item 1" or by the food name, or listed in order.
    NO_ANSWER when there is none; a JSON null counts as an explicit "none"."""
    if isinstance(choice, list):
        return (choice[n - 1] if choice[n - 1] is not None else "none") if n <= len(choice) else NO_ANSWER
    if isinstance(choice, dict):
        for key in (str(n), f"item {n}", f"item{n}", item["food"], item["food"].lower()):
            if key in choice:
                return choice[key] if choice[key] is not None else "none"
    return NO_ANSWER


def _candidate_index(answer, cands):
    """'a', 'A', '(a)', 'a) Chapati/Roti', 2, or an entry's name -> index; None when unreadable or 'none'."""
    if isinstance(answer, dict):
        answer = answer.get("letter") or answer.get("choice") or answer.get("answer")
    text = str(answer if answer is not None else "").strip().lower()
    if re.fullmatch(r"\d+", text):  # 1-based position
        return int(text) - 1 if 1 <= int(text) <= len(cands) else None
    m = re.match(r"\W*([a-j])(?![a-z])", text)
    if m and LETTERS.index(m.group(1)) < len(cands):
        return LETTERS.index(m.group(1))
    names = [food["name"].lower() for _, food in cands]
    return names.index(text) if text in names else None


def pick_matches(items, candidates, generate):
    """For each item: (food or None, how). Unreadable answers fall back to a near-exact name match."""
    blocks = []
    for n, (item, cands) in enumerate(zip(items, candidates), 1):
        lines = [f'{n}. "{item["food"]}" ({item["quantity"]:g} {item["unit"] or "serving"})']
        lines += [f"   {LETTERS[j]}) {food['name']} [{SOURCE_LABELS[food['source']]}, "
                  f"{food['per100']['calories']:.0f} kcal/100 g]" for j, (_, food) in enumerate(cands)]
        blocks.append("\n".join(lines))
    try:
        choice = _parse_json(_ask(generate, "pick", PICK_PROMPT.format(items="\n".join(blocks))))
    except Exception as e:
        print(f"[analyze-meal] pick unreadable: {e}")
        choice = None
    matches = []
    for n, (item, cands) in enumerate(zip(items, candidates), 1):
        answer = _answer_for(choice, n, item)
        idx = None if answer is NO_ANSWER else _candidate_index(answer, cands)
        if idx is not None:
            matches.append((cands[idx][1], "database"))
        elif isinstance(answer, str) and NONE_ANSWER.match(answer) and answer.strip():
            matches.append((None, "estimate"))  # Granite says no entry fits
        elif cands and cands[0][0] >= AUTO_PICK_SCORE:
            matches.append((cands[0][1], "search"))
        else:
            matches.append((None, "estimate"))
    return matches


def portion_grams(item, food):
    """Weight eaten. Deterministic where possible, Granite's grams only as a last resort."""
    quantity, unit = item["quantity"], _singular(item["unit"])
    serving_unit = _singular(food.get("serving_unit") or "")
    serving_g = _number(food.get("serving_g"))
    last_word = unit.split()[-1] if unit else ""
    if unit in WEIGHT_UNITS:
        grams = quantity * WEIGHT_UNITS[unit]
    elif serving_g and unit and unit == serving_unit:  # "1 plate biryani" -> INDB's own plate
        grams = quantity * serving_g
    elif last_word in HOUSEHOLD_UNITS:  # "1 katori dal", "1 small bowl"
        grams = quantity * HOUSEHOLD_UNITS[last_word]
    elif serving_g and (unit == "serving" or (
            (unit in COUNT_UNITS or unit in _singular(item["food"]).split() or unit in serving_unit.split())
            and not VESSEL_UNIT.search(serving_unit))):  # "3 roti" -> 3 x INDB's 36 g chapati
        grams = quantity * serving_g
    elif item["grams"] > 0:
        grams = item["grams"]
    else:
        grams = quantity * 100  # nothing better known; flagged by the caller
    return min(grams, MAX_GRAMS)


def estimate_portions(items, generate):
    """Granite's own estimate for portions with no usable database match, values for the whole portion."""
    portions = "\n".join(f"{n}. {it['food']}, {it['grams_eaten']:.0f} g" for n, it in enumerate(items, 1))
    try:
        rows = _as_list(_parse_json(_ask(generate, "estimate", ESTIMATE_PROMPT.format(portions=portions))))
    except Exception as e:
        print(f"[analyze-meal] estimate unreadable: {e}")
        rows = []
    estimates = []
    for n, item in enumerate(items):
        row = rows[n] if n < len(rows) and isinstance(rows[n], dict) else {}
        values = {k: _number(row.get(k)) for k in NUTRIENTS}
        if not values["calories"]:
            values["calories"] = item["kcal"]  # at least keep the rough calorie guess from the parse step
        estimates.append(values)
    return estimates


def analyze(meal, generate):
    """Return totals, a per-food breakdown with sources, and a one-line analysis.

    generate(prompt) -> str is the LLM call.
    """
    items = parse_meal(meal, generate)
    candidates = [find_candidates(it) for it in items]
    matches = pick_matches(items, candidates, generate)

    breakdown, to_estimate = [], []
    for item, (food, how) in zip(items, matches):
        entry = {"food": item["food"], "quantity": item["quantity"], "unit": item["unit"]}
        if food is not None:
            grams = portion_grams(item, food)
            values = {k: food["per100"][k] * grams / 100 for k in NUTRIENTS}
            guess = item["kcal"]
            if guess >= 30 and not 1 / MAX_KCAL_RATIO <= max(values["calories"], 1) / guess <= MAX_KCAL_RATIO:
                entry["note"] = (f"'{food['name']}' would give {values['calories']:.0f} kcal, far from the "
                                 f"expected ~{guess:.0f}, so it was not used")
                food, how = None, "estimate"
        if food is None:
            item["grams_eaten"] = portion_grams(item, {})
            entry.update(grams=round(item["grams_eaten"]), match=item["food"], source="AI estimate")
            to_estimate.append((entry, item))
        else:
            entry.update(grams=round(grams), match=food["name"], source=food["source"],
                         **{k: round(v, 1) for k, v in values.items()})
        entry["how"] = how
        entry["estimated"] = food is None
        breakdown.append(entry)

    if to_estimate:
        for (entry, _), values in zip(to_estimate, estimate_portions([it for _, it in to_estimate], generate)):
            entry.update({k: round(v, 1) for k, v in values.items()})

    totals = {k: sum(e[k] for e in breakdown) for k in NUTRIENTS}
    result = {k: round(v, 1) for k, v in totals.items()}
    result["calories"] = round(totals["calories"])
    try:
        sentence = generate(ANALYSIS_PROMPT.format(meal=meal, **result)).strip().splitlines()
        result["analysis"] = sentence[0].strip() if sentence else ""
    except Exception as e:
        print(f"[analyze-meal] analysis sentence failed: {e}")
        result["analysis"] = ""
    result["meal"] = meal
    result["items"] = breakdown
    return result
