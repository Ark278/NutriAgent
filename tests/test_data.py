"""Sanity checks on api/data/foods.csv: catch source-data errors before they reach a meal total."""
import os
import re
import tempfile
import unittest
import zipfile

from helpers import food_lookup, food_named

import build_food_db

FOODS = food_lookup.FOODS


class DataSanityTests(unittest.TestCase):
    def test_values_are_physically_possible(self):
        for f in FOODS:
            v = f["per100"]
            with self.subTest(food=f["name"]):
                self.assertTrue(all(v[k] >= 0 for k in food_lookup.NUTRIENTS))
                self.assertLessEqual(v["protein"] + v["carbs"] + v["fat"], 100.5)  # per 100 g
                self.assertLessEqual(v["calories"], 902)  # nothing beats pure fat

    def test_indian_energy_matches_macros(self):
        # Catches rows like INDB's "Lentil soup" (31 kcal but macros worth 159) and IFCT oils at 0 kcal.
        for f in FOODS:
            if f["source"] in ("INDB", "IFCT"):
                with self.subTest(food=f["name"]):
                    self.assertFalse(build_food_db.energy_mismatch({"kcal": f["per100"]["calories"], **f["per100"]}))

    def test_no_deep_fried_rows_with_all_frying_oil_counted(self):
        # INDB lists poori at 738 kcal/100 g with 78 g fat; real poori is ~300 kcal.
        for f in FOODS:
            v = f["per100"]
            if f["source"] == "INDB" and v["fat"] > 20 and not build_food_db.FATTY_FOODS.search(f["name"]):
                with self.subTest(food=f["name"]):
                    self.assertLessEqual(v["fat"], 0.7 * (v["protein"] + v["carbs"] + v["fat"]))

    def test_no_dry_grains_or_pulses(self):
        # Raw dal is ~330 kcal/100 g, cooked dal ~60-120: matching "dal" to raw dal triples the calories.
        dry_staple = re.compile(r"^(rice|lentils|beans|chickpeas|pigeon peas|peas, (green, )?split|mung|pasta|"
                                r"noodles|quinoa|millet|barley|wheat|spaghetti|macaroni|couscous|bulgur)\b.*\b(raw|dry|"
                                r"uncooked)\b(?!.*mix)|^(red|bengal|black|green) gram, (dal|whole)", re.I)
        for f in FOODS:
            if dry_staple.search(f["name"]):
                with self.subTest(food=f["name"]):
                    self.assertLess(f["per100"]["calories"], 250)

    def test_no_unprepared_packet_mixes(self):
        for f in FOODS:
            with self.subTest(food=f["name"]):
                if build_food_db.UNPREPARED.search(f["name"]):
                    self.assertRegex(f["name"], r"\bprepared\b")  # "dry mix, prepared with milk" is as eaten

    def test_reference_values(self):
        # Well-known per-100 g values, so a broken build (wrong column, kJ as kcal) shows up.
        for name, kcal in [("Ghee", 900), ("Milk, whole, Cow", 73), ("Yogurt, plain, whole milk", 61),
                           ("Boiled rice (Uble chawal)", 117), ("Chapati/Roti", 202), ("Bananas, raw", 89),
                           ("Egg, whole, cooked, hard-boiled", 155)]:
            with self.subTest(food=name):
                self.assertAlmostEqual(food_named(name)["per100"]["calories"], kcal, delta=kcal * 0.05)

    def test_curated_aliases_point_at_real_foods(self):
        present = {(f["source"], f["code"]) for f in FOODS}
        for key in build_food_db.EXTRA_ALIASES:
            with self.subTest(food=key):
                self.assertIn(key, present)

    def test_indb_serving_weights_are_plausible(self):
        for f in FOODS:
            if f["serving_g"]:
                with self.subTest(food=f["name"]):
                    self.assertTrue(1 <= float(f["serving_g"]) <= 2000)


class BuildScriptTests(unittest.TestCase):
    def test_reads_fdc_csv_zip_and_skips_dry_staples(self):
        food = ('"fdc_id","data_type","description","food_category_id","publication_date"\n'
                '"1","sr_legacy_food","Yogurt, plain, whole milk","1","2019-04-01"\n'
                '"2","foundation_food","Lentils, dry","16","2020-10-30"\n'
                '"3","sub_sample_food","Lentils, dry, sample 1","16","2020-10-30"\n'
                '"4","sr_legacy_food","Lentils, mature seeds, cooked, boiled","16","2019-04-01"\n')
        nutrient = ('"id","fdc_id","nutrient_id","amount"\n'
                    '"10","1","1008","61"\n"11","1","1003","3.47"\n"12","1","1004","3.25"\n"13","1","1005","4.66"\n'
                    '"20","2","1003","24.6"\n"21","2","1004","1.06"\n"22","2","1005","63.4"\n"23","2","2047","352"\n'
                    '"30","3","1003","25"\n'
                    '"40","4","1003","9.02"\n"41","4","1004","0.38"\n"42","4","1005","20.13"\n')
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "fdc.zip")
            with zipfile.ZipFile(path, "w") as zf:
                zf.writestr("FoodData_Central_x/food.csv", food)
                zf.writestr("FoodData_Central_x/food_nutrient.csv", nutrient)
            rows = {r["code"]: r for r in build_food_db.usda_rows(path)}
        self.assertEqual(set(rows), {"1", "2", "4"})  # lab sub-samples skipped
        self.assertEqual((rows["1"]["kcal"], rows["1"]["protein"], rows["1"]["fiber"]), (61.0, 3.47, 0.0))
        self.assertEqual(rows["2"]["kcal"], 352.0)  # Atwater energy used when 1008 is missing
        self.assertEqual(rows["4"]["kcal"], round(4 * 9.02 + 4 * 20.13 + 9 * 0.38, 1))  # derived when no energy
        self.assertEqual(build_food_db.reject_reason(rows["2"]), "USDA: dry grain or pulse")
        self.assertIsNone(build_food_db.reject_reason(rows["4"]))

    def test_rejects_known_bad_rows(self):
        poori = {"source": "INDB", "code": "X", "name": "Poori", "kcal": 738, "protein": 1.4, "carbs": 8.2, "fat": 77.6}
        ghee = {"source": "IFCT", "code": "T013", "name": "Ghee", "kcal": 0, "protein": 0, "carbs": 0, "fat": 100}
        raw_dal = {"source": "IFCT", "code": "B021", "name": "Red gram, dal", "kcal": 331, "protein": 21.7,
                   "carbs": 55.2, "fat": 1.6}
        self.assertEqual(build_food_db.reject_reason(poori), "INDB: deep-fried recipe counts all the frying oil")
        self.assertEqual(build_food_db.reject_reason(raw_dal), "IFCT: dry grain or pulse")
        self.assertIsNone(build_food_db.reject_reason(ghee))
        self.assertEqual(ghee["kcal"], 900)  # recomputed from fat


if __name__ == "__main__":
    unittest.main()
