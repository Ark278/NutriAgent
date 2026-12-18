"""Each pipeline step on its own, including the odd answers an 8B model gives."""
import math
import unittest

from helpers import ScriptedGranite, food_lookup, food_named

fl = food_lookup


def item(food="roti", quantity=1, unit="piece", grams=0, kcal=0, other_names=()):
    return {"food": food, "quantity": quantity, "unit": unit, "grams": grams, "kcal": kcal,
            "other_names": list(other_names)}


class NumberTests(unittest.TestCase):
    def test_numbers_in_any_shape(self):
        cases = [(150, 150), ("150", 150), ("150 g", 150), ("~150g", 150), ("1/2", 0.5), ("½", 0.5), ("1½", 1.5),
                 ("1.5", 1.5), (".5", 0.5), (2.0, 2)]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(fl._number(raw), expected)

    def test_junk_gives_the_default(self):
        for raw in (None, "", "some", True, -5, math.nan, math.inf, [], {}):
            with self.subTest(raw=raw):
                self.assertEqual(fl._number(raw, 7.0), 7.0)


class ParseTests(unittest.TestCase):
    def parse(self, answer):
        return fl.parse_meal("meal", ScriptedGranite(answer))

    def test_plain_answer(self):
        items = self.parse([{"food": "roti", "quantity": 3, "unit": "piece", "grams": 105, "kcal": 300,
                             "other_names": ["chapati"]}])
        self.assertEqual(items, [item("roti", 3, "piece", 105, 300, ["chapati"])])

    def test_text_and_code_fences_around_the_json(self):
        items = self.parse('Sure! Here it is:\n```json\n[{"food": "idli", "quantity": 2}]\n```\nEnjoy.')
        self.assertEqual([i["food"] for i in items], ["idli"])

    def test_wrapped_or_single_object(self):
        self.assertEqual(self.parse('{"foods": [{"food": "idli"}, {"food": "sambar"}]}')[1]["food"], "sambar")
        self.assertEqual(self.parse('{"food": "poha", "quantity": 1}')[0]["food"], "poha")

    def test_numbers_as_strings_and_names_as_text(self):
        [it] = self.parse('[{"name": "dal", "quantity": "1/2", "unit": "bowl", "grams": "125 g", '
                          '"kcal": "about 90", "other_names": "lentil curry, toor dal"}]')
        self.assertEqual((it["food"], it["quantity"], it["grams"], it["kcal"]), ("dal", 0.5, 125, 90))
        self.assertEqual(it["other_names"], ["lentil curry", "toor dal"])

    def test_missing_quantity_means_one(self):
        self.assertEqual(self.parse('[{"food": "dosa", "quantity": null}]')[0]["quantity"], 1.0)

    def test_nothing_usable_is_an_error(self):
        for answer in ("[]", '[{"quantity": 2}]', "I could not find any food."):
            with self.subTest(answer=answer), self.assertRaises(ValueError):
                self.parse(answer)


class PortionTests(unittest.TestCase):
    roti = food_named("Chapati/Roti")            # INDB serving: 1 chapati = 36 g
    dal = food_named("Mixed dal")                # INDB serving: 1 bowl = 298 g
    paneer_curry = food_named("Paneer in butter sauce")  # INDB serving: 1 bowl = 157 g
    milk = food_named("Milk, whole, Cow")        # no serving size

    def grams(self, db_food, **kw):
        return fl.portion_grams(item(**kw), db_food)

    def test_counted_pieces_use_the_dish_serving_weight(self):
        for unit in ("piece", "pieces", "roti", "rotis", "chapati", "", "serving", "medium"):
            with self.subTest(unit=unit):
                self.assertEqual(self.grams(self.roti, quantity=3, unit=unit, grams=999), 108)

    def test_weights_and_volumes(self):
        self.assertEqual(self.grams(self.milk, food="milk", quantity=200, unit="ml"), 200)
        self.assertEqual(self.grams(self.milk, food="milk", quantity=0.5, unit="l"), 500)
        self.assertEqual(self.grams(self.milk, food="milk", quantity=150, unit="grams"), 150)

    def test_household_measures(self):
        self.assertEqual(self.grams(self.dal, food="dal", quantity=1, unit="katori"), 150)
        self.assertEqual(self.grams(self.milk, food="milk", quantity=1, unit="glass"), 250)
        self.assertEqual(self.grams(self.milk, food="milk", quantity=2, unit="cups"), 400)
        self.assertEqual(self.grams(self.milk, food="ghee", quantity=2, unit="tbsp"), 30)
        self.assertEqual(self.grams(self.milk, food="ghee", quantity=1, unit="teaspoon"), 5)

    def test_unit_matching_the_dish_serving_uses_its_weight(self):
        self.assertEqual(self.grams(self.dal, food="dal", quantity=2, unit="bowls"), 596)

    def test_piece_of_a_bowl_dish_does_not_use_the_bowl_weight(self):
        self.assertEqual(self.grams(self.paneer_curry, food="paneer butter masala", quantity=1, unit="piece",
                                    grams=60), 60)

    def test_unknown_unit_falls_back_to_granite_then_100_g(self):
        self.assertEqual(self.grams(self.milk, food="milk", quantity=1, unit="handful", grams=40), 40)
        self.assertEqual(self.grams(self.milk, food="milk", quantity=2, unit="handful", grams=0), 200)

    def test_absurd_amounts_are_capped(self):
        self.assertEqual(self.grams(self.milk, food="milk", quantity=50, unit="l"), fl.MAX_GRAMS)


class PickTests(unittest.TestCase):
    items = [item("roti", 3, "piece", other_names=["chapati"]), item("dal tadka", 1, "katori")]

    def picks(self, answer):
        cands = [fl.find_candidates(i) for i in self.items]
        return [(f["name"] if f else None, how) for f, how in
                fl.pick_matches(self.items, cands, ScriptedGranite([], pick=answer))]

    def test_answer_shapes(self):
        both = [("Chapati/Roti", "database"), ("Mixed dal", "database")]
        for answer in ('{"1": "a", "2": "a"}', '{"1": "A", "2": "(a)"}', '{"1": "a) Chapati/Roti", "2": "a."}',
                       '{"1": 1, "2": "1"}', '["a", "a"]', '{"roti": "a", "dal tadka": "a"}',
                       '{"item 1": "a", "item 2": "a"}', '{"1": "Chapati/Roti", "2": "mixed dal"}',
                       'Answer: {"1": "a", "2": "a"} because they match.'):
            with self.subTest(answer=answer):
                self.assertEqual(self.picks(answer), both)

    def test_explicit_none_means_estimate(self):
        for none in ('"none"', '"None"', '"-"', "null", '"no match"'):
            with self.subTest(none=none):
                self.assertEqual(self.picks('{"1": "a", "2": %s}' % none)[1], (None, "estimate"))

    def test_unreadable_answer_falls_back_to_a_confident_search_match(self):
        for answer in ("I am not sure.", '{"1": "z"}', "{broken json", ""):
            with self.subTest(answer=answer):
                self.assertEqual(self.picks(answer), [("Chapati/Roti", "search"), ("Mixed dal", "search")])

    def test_unreadable_answer_without_confident_match_means_estimate(self):
        self.items = [item("samosa", 2)]
        self.assertEqual(self.picks("hmm"), [(None, "estimate")])


class AnalyzeTests(unittest.TestCase):
    def test_wrong_pick_far_from_the_calorie_guess_is_rejected(self):
        # Granite picks ghee (900 kcal/100 g) for a katori of dal it guessed at ~160 kcal.
        gran = ScriptedGranite([{"food": "dal tadka", "quantity": 1, "unit": "katori", "grams": 150, "kcal": 160}],
                               pick=None, estimates=[{"calories": 170, "protein": 8, "carbs": 20, "fat": 6,
                                                      "fiber": 4}])
        ghee = food_named("Ghee")
        original = fl.find_candidates
        fl.find_candidates = lambda it: [(1.0, ghee)]
        try:
            gran.expect = ["Ghee"]
            r = fl.analyze("1 katori dal tadka", gran)
        finally:
            fl.find_candidates = original
        [it] = r["items"]
        self.assertEqual((it["source"], it["how"], r["calories"]), ("AI estimate", "estimate", 170))
        self.assertIn("Ghee", it["note"])

    def test_missing_estimate_keeps_the_calorie_guess(self):
        gran = ScriptedGranite([{"food": "mystery stew", "quantity": 1, "unit": "bowl", "grams": 250, "kcal": 300}],
                               expect=[None], estimates=[])
        r = fl.analyze("mystery stew", gran)
        self.assertEqual((r["calories"], r["items"][0]["estimated"]), (300, True))

    def test_totals_are_the_sum_of_the_items(self):
        gran = ScriptedGranite([{"food": "roti", "quantity": 2, "unit": "piece"},
                                {"food": "ghee", "quantity": 1, "unit": "tsp"}], expect=["Chapati/Roti", "Ghee"])
        r = fl.analyze("2 roti with ghee", gran)
        for k in fl.NUTRIENTS:
            with self.subTest(nutrient=k):
                self.assertAlmostEqual(r[k], sum(i[k] for i in r["items"]), delta=0.6)
        self.assertEqual(r["calories"], round(2.0231 * 72 + 45))

    def test_response_keeps_the_fields_the_ui_reads(self):
        gran = ScriptedGranite([{"food": "idli", "quantity": 2}], expect=["Idli"])
        r = fl.analyze("2 idli", gran)
        for key in ("calories", "protein", "carbs", "fat", "fiber", "analysis", "meal", "items"):
            self.assertIn(key, r)
        for key in ("food", "grams", "match", "source", "how", "estimated", "calories"):
            self.assertIn(key, r["items"][0])


if __name__ == "__main__":
    unittest.main()
