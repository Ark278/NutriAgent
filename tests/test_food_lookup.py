"""Run with: python -m unittest discover tests"""
import json
import os
import sys
import tempfile
import unittest
import zipfile

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path[:0] = [os.path.join(ROOT, "api"), os.path.join(ROOT, "scripts")]
import build_food_db  # noqa: E402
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
        names = [f["name"] for f in fl.find_candidates({"food": "white rice", "other_names": ["boiled rice"]})]
        self.assertIn("Boiled rice (Uble chawal)", names)

    def test_generic_usda_entry_wins_short_name_ties(self):
        self.assertTrue(fl.search_local("apple", 1, ("USDA",))[0][1]["name"].startswith("Apples, raw"))
        self.assertTrue(fl.search_local("yogurt", 2, ("USDA",))[0][1]["name"].startswith("Yogurt, plain"))

    def test_candidates_include_both_indian_and_usda(self):
        sources = [f["source"] for f in fl.find_candidates({"food": "rice", "other_names": []})]
        self.assertEqual(sources.count("USDA"), fl.USDA_CANDIDATES)
        self.assertEqual(len(sources) - sources.count("USDA"), fl.INDIAN_CANDIDATES)


class AnalyzeTests(unittest.TestCase):
    def test_totals_come_from_database(self):
        gen = fake_llm(
            parse=[{"food": "roti", "quantity": 2, "unit": "piece", "grams": 80, "other_names": []},
                   {"food": "idli", "quantity": 2, "unit": "idli", "grams": 80, "other_names": []}],
            pick={"1": "a", "2": "a"})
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
        r = fl.analyze("a bowl of mystery stew", gen)
        self.assertEqual(r["calories"], 200)
        self.assertEqual(r["protein"], 10.0)
        self.assertTrue(r["items"][0]["estimated"])

    def test_no_foods_raises(self):
        with self.assertRaises(ValueError):
            fl.analyze("hello", fake_llm(parse=[], pick={}))


class UsdaBuildTests(unittest.TestCase):
    def test_reads_fdc_csv_zip(self):
        food = ('"fdc_id","data_type","description","food_category_id","publication_date"\n'
                '"1","sr_legacy_food","Yogurt, plain, whole milk","1","2019-04-01"\n'
                '"2","foundation_food","Lentils, dry","16","2020-10-30"\n'
                '"3","sub_sample_food","Lentils, dry, sample 1","16","2020-10-30"\n')
        nutrient = ('"id","fdc_id","nutrient_id","amount"\n'
                    '"10","1","1008","61"\n"11","1","1003","3.47"\n"12","1","1004","3.25"\n"13","1","1005","4.66"\n'
                    '"20","2","1003","24.6"\n"21","2","1004","1.06"\n"22","2","1005","63.4"\n"23","2","2047","352"\n'
                    '"30","3","1003","25"\n')
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "fdc.zip")
            with zipfile.ZipFile(path, "w") as zf:
                zf.writestr("FoodData_Central_x/food.csv", food)
                zf.writestr("FoodData_Central_x/food_nutrient.csv", nutrient)
            rows = {r["code"]: r for r in build_food_db.usda_rows(path)}
        self.assertEqual(set(rows), {"1", "2"})  # lab sub-samples skipped
        self.assertEqual((rows["1"]["kcal"], rows["1"]["protein"], rows["1"]["fiber"]), (61.0, 3.47, 0.0))
        self.assertEqual(rows["2"]["kcal"], 352.0)  # Atwater energy used when 1008 is missing


if __name__ == "__main__":
    unittest.main()
