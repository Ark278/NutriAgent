"""Run meals through the real Granite model and check the calorie totals.

The unit tests replay a scripted Granite; this finds the bugs that only the real model causes
(odd JSON, wrong picks, bad portion guesses). Needs the same .env as the app (IBM_API_KEY,
IBM_PROJECT_ID) and the packages in requirements.txt.

    python scripts/eval_meals.py                      # every meal in tests/golden_meals.json
    python scripts/eval_meals.py "2 roti and dal"     # any meals, printed with their breakdown
    python scripts/eval_meals.py --verbose ...        # also print Granite's raw answers
"""
import contextlib
import io
import json
import os
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "api"))

import food_lookup  # noqa: E402
from app import get_json_model  # noqa: E402  (same model settings as the live endpoint)


def main(args):
    verbose = "--verbose" in args
    args = [a for a in args if a != "--verbose"]
    if args:
        meals = [{"meal": m, "kcal": None} for m in args]
    else:
        with open(os.path.join(ROOT, "tests", "golden_meals.json"), encoding="utf-8") as f:
            meals = json.load(f)["meals"]

    model = get_json_model()

    def generate(prompt):
        return model.generate_text(prompt=prompt).strip()

    failures = 0
    for meal in meals:
        raw = io.StringIO()
        try:
            with contextlib.redirect_stdout(sys.stdout if verbose else raw):
                result = food_lookup.analyze(meal["meal"], generate)
        except Exception as e:
            failures += 1
            print(f"ERROR  {meal['meal']}: {e}\n{raw.getvalue()}")
            continue
        expected = meal.get("kcal")
        ok = expected is None or expected[0] <= result["calories"] <= expected[1]
        failures += not ok
        label = "" if expected is None else ("PASS" if ok else "FAIL")
        wanted = "" if expected is None else f"  (expected {expected[0]}-{expected[1]})"
        print(f"{label:4s}  {result['calories']:5d} kcal{wanted}  {meal['meal']}")
        for i in result["items"]:
            note = f"  NOTE: {i['note']}" if i.get("note") else ""
            print(f"        {i['food']}: {i['grams']} g -> {i['match']} [{i['source']}, {i['how']}] "
                  f"{i['calories']} kcal{note}")
    if any(m.get("kcal") for m in meals):
        print(f"\n{len(meals) - failures}/{len(meals)} meals within range")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
