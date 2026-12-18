"""Run with: python -m unittest discover tests"""
import io
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "api"))
import food_lookup as fl  # noqa: E402


def fake_llm(parse, pick, estimate=None):
    """Stand-in for Granite: answers each pipeline prompt with canned JSON."""
    def generate(prompt):
        if prompt.startswith("Split this meal"):
            return json.dumps(parse)
        if prompt.startswith("Match each food"):
            return "Here you go: " + json.dumps(pick)
        if prompt.startswith("Estimate the nutrients"):
            return json.dumps(estimate or [])
        return "A balanced meal.\nextra line"
    return generate


class SearchTests(unittest.TestCase):
    def test_exact_and_alias_names(self):
        self.assertEqual(fl.search_local("roti")[0][1]["name"], "Chapati/Roti")
        self.assertEqual(fl.search_local("chapathi")[0][1]["name"], "Chapati/Roti")  # misspelling
        self.assertEqual(fl.search_local("Uble chawal")[0][1]["name"], "Boiled rice (Uble chawal)")
        self.assertEqual(fl.search_local("milk")[0][1]["name"].split(",")[0], "Milk")

    def test_other_names_widen_candidates(self):
        with mock.patch.object(fl, "search_usda", return_value=[]):
            names = [f["name"] for f in fl.find_candidates({"food": "white rice", "other_names": ["boiled rice"]}, "K")]
        self.assertIn("Boiled rice (Uble chawal)", names)


class AnalyzeTests(unittest.TestCase):
    def test_totals_come_from_database(self):
        gen = fake_llm(
            parse=[{"food": "roti", "quantity": 2, "unit": "piece", "grams": 80, "other_names": []},
                   {"food": "idli", "quantity": 2, "unit": "idli", "grams": 80, "other_names": []}],
            pick={"1": "a", "2": "a"})
        with mock.patch.object(fl, "search_usda", return_value=[]):
            r = fl.analyze("2 roti, 2 idli", gen)
        roti = next(f for f in fl.FOODS if f["name"] == "Chapati/Roti")
        idli = next(f for f in fl.FOODS if f["name"] == "Idli")
        # idli unit matches INDB's own serving unit, so its serving weight wins over the LLM's 80 g
        idli_g = 2 * float(idli["serving_g"])
        expected = roti["per100"]["calories"] * 0.8 + idli["per100"]["calories"] * idli_g / 100
        self.assertEqual(r["calories"], round(expected))
        self.assertEqual([i["source"] for i in r["items"]], ["INDB", "INDB"])
        self.assertEqual(r["items"][1]["grams"], round(idli_g))
        self.assertEqual(r["analysis"], "A balanced meal.")
        self.assertEqual(r["meal"], "2 roti, 2 idli")

    def test_unmatched_item_is_estimated_and_flagged(self):
        gen = fake_llm(
            parse=[{"food": "mystery stew", "quantity": 1, "unit": "bowl", "grams": 200}],
            pick={"1": "none"},
            estimate=[{"food": "mystery stew", "calories": 100, "protein": 5, "carbs": 10, "fat": 4, "fiber": 2}])
        with mock.patch.object(fl, "search_usda", return_value=[]):
            r = fl.analyze("a bowl of mystery stew", gen)
        self.assertEqual(r["calories"], 200)
        self.assertEqual(r["protein"], 10.0)
        self.assertTrue(r["items"][0]["estimated"])

    def test_no_foods_raises(self):
        with self.assertRaises(ValueError):
            fl.analyze("hello", fake_llm(parse=[], pick={}))


class UsdaTests(unittest.TestCase):
    def test_parses_search_response(self):
        body = {"foods": [{"fdcId": 1, "description": "Peanut butter, smooth", "foodNutrients": [
            {"nutrientNumber": "208", "unitName": "KCAL", "value": 588},
            {"nutrientNumber": "203", "unitName": "G", "value": 25},
            {"nutrientNumber": "204", "unitName": "G", "value": 50},
            {"nutrientNumber": "205", "unitName": "G", "value": 20},
            {"nutrientNumber": "291", "unitName": "G", "value": 6}]}]}
        fl._usda_search_cached.cache_clear()
        with mock.patch("urllib.request.urlopen", return_value=io.BytesIO(json.dumps(body).encode())):
            foods = fl.search_usda("peanut butter", "K")
        self.assertEqual(foods[0]["per100"], {"calories": 588, "protein": 25, "carbs": 20, "fat": 50, "fiber": 6})

    def test_network_error_returns_empty(self):
        fl._usda_search_cached.cache_clear()
        with mock.patch("urllib.request.urlopen", side_effect=OSError("down")):
            self.assertEqual(fl.search_usda("anything", "K"), [])


if __name__ == "__main__":
    unittest.main()
