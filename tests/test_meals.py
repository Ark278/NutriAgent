"""Whole meals from golden_meals.json, replayed through the pipeline with a scripted Granite.

A failure here means a correct Granite answer still produced a wrong total: missing or
misranked food entries, bad portion weights, or bad data.
"""
import unittest

from helpers import GOLDEN_MEALS, ScriptedGranite, food_lookup


def run(meal, **granite):
    gran = ScriptedGranite(meal["parse"], expect=meal["expect"], estimates=meal.get("estimates"), **granite)
    return food_lookup.analyze(meal["meal"], gran), gran


def describe(result):
    return "; ".join(f"{i['food']} {i['grams']} g -> {i['match']} [{i['source']}] {i['calories']} kcal"
                     for i in result["items"])


class GoldenMealTests(unittest.TestCase):
    def test_matches_the_expected_entries(self):
        for meal in GOLDEN_MEALS:
            with self.subTest(meal=meal["meal"]):
                result, gran = run(meal)
                self.assertEqual(gran.missing, [], "expected entries missing from the candidates")
                matches = [None if i["estimated"] else i["match"] for i in result["items"]]
                self.assertEqual(matches, meal["expect"])

    def test_calories_are_realistic(self):
        for meal in GOLDEN_MEALS:
            with self.subTest(meal=meal["meal"]):
                result, _ = run(meal)
                lo, hi = meal["kcal"]
                self.assertTrue(lo <= result["calories"] <= hi,
                                f"{result['calories']} kcal not in {lo}-{hi}: {describe(result)}")

    def test_calories_are_realistic_even_when_the_pick_is_garbled(self):
        for meal in GOLDEN_MEALS:
            if meal["lazy_ok"]:
                with self.subTest(meal=meal["meal"]):
                    result, _ = run(meal, pick="Sorry, I can't decide.")
                    lo, hi = meal["kcal"]
                    self.assertTrue(lo <= result["calories"] <= hi,
                                    f"{result['calories']} kcal not in {lo}-{hi}: {describe(result)}")

    def test_macros_add_up_to_the_calories(self):
        # 4/4/9 kcal per gram of protein/carbs/fat; database rows are checked, so totals should agree.
        for meal in GOLDEN_MEALS:
            with self.subTest(meal=meal["meal"]):
                r, _ = run(meal)
                from_macros = 4 * r["protein"] + 4 * r["carbs"] + 9 * r["fat"]
                self.assertAlmostEqual(r["calories"], from_macros, delta=max(30, 0.2 * r["calories"]))


if __name__ == "__main__":
    unittest.main()
