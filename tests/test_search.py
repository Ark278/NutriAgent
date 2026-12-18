"""Food search: the right entry must come first for everyday foods, so even a lazy pick is right."""
import unittest

from helpers import food_lookup

# (what a person types, other names Granite might add, the entry that should rank first)
TOP_MATCHES = [
    ("roti", [], "Chapati/Roti"),
    ("chapathi", [], "Chapati/Roti"),  # misspelt
    ("phulka", [], "Chapati/Roti"),
    ("dal tadka", [], "Mixed dal"),
    ("dal fry", [], "Mixed dal"),
    ("toor dal", [], "Mixed dal"),
    ("rajma", [], "Kidney bean curry (Rajmah curry)"),
    ("chole", [], "Chickpeas curry (Safed channa curry)"),
    ("paneer butter masala", [], "Paneer in butter sauce"),
    ("palak paneer", [], "Spinach paneer (Palak paneer)"),
    ("white rice", [], "Boiled rice (Uble chawal)"),
    ("rice", [], "Boiled rice (Uble chawal)"),
    ("idli", [], "Idli"),
    ("sambar", [], "Sambar"),
    ("masala dosa", [], "Masala dosa"),
    ("poha", [], "Poha"),
    ("aloo paratha", [], "Potato parantha/paratha (Aloo ka parantha/paratha)"),
    ("paratha", [], "Plain parantha/paratha"),
    ("masala chai", [], "Hot tea (Garam Chai)"),
    ("chai", [], "Hot tea (Garam Chai)"),
    ("curd", [], "Yogurt, plain, whole milk"),
    ("dahi", [], "Yogurt, plain, whole milk"),
    ("milk", [], "Milk, whole, Cow"),
    ("ghee", [], "Ghee"),
    ("omelette", [], "Egg, whole, cooked, omelet"),
    ("egg bhurji", [], "Scrambled egg (Ande ki bhurji)"),
    ("bread", [], "Bread, white, commercially prepared (includes soft bread crumbs)"),
    ("brown bread", [], "Bread, whole-wheat, commercially prepared"),
    ("black coffee", [], "Beverages, coffee, brewed, prepared with tap water"),
    ("chaas", [], "Lassi (salted)"),
    ("butter chicken", [], "Butter chicken"),
    ("chicken curry", [], "Chicken curry"),
    ("naan", [], "Naan"),
    ("aloo sabzi", [], "Potato curry (Aloo ki sabzi)"),
    ("khichdi", [], "Plain khitchdi (Plain khichri/khichdi)"),
    ("chicken breast", [], "Chicken, broilers or fryers, breast, meat only, cooked, roasted"),
]

# Everyday foods whose right entry must at least be among the candidates Granite chooses from.
IN_CANDIDATES = [
    ("boiled egg", ["egg, hard-boiled"], "Boiled egg (Ubla anda)"),
    ("banana", [], "Banana, ripe, robusta"),
    ("apple", [], "Apple, big"),
    ("peanut butter", [], "Peanut Butter, smooth (Includes foods for USDA's Food Distribution Program)"),
    ("coconut chutney", [], "Coconut chutney (Nariyal ki chutney)"),
    ("orange juice", [], "Orange juice, raw (Includes foods for USDA's Food Distribution Program)"),
]


def candidates(food, other_names=()):
    return [f for _, f in food_lookup.find_candidates({"food": food, "other_names": list(other_names)})]


class SearchTests(unittest.TestCase):
    def test_everyday_foods_rank_first(self):
        for food, other, expected in TOP_MATCHES:
            with self.subTest(food=food):
                self.assertEqual(candidates(food, other)[0]["name"], expected)

    def test_top_match_is_confident_enough_to_auto_pick(self):
        for food, other, _ in TOP_MATCHES:
            with self.subTest(food=food):
                score, _ = food_lookup.find_candidates({"food": food, "other_names": other})[0]
                self.assertGreaterEqual(score, food_lookup.AUTO_PICK_SCORE)

    def test_everyday_foods_are_among_candidates(self):
        for food, other, expected in IN_CANDIDATES:
            with self.subTest(food=food):
                self.assertIn(expected, [f["name"] for f in candidates(food, other)])

    def test_unknown_dish_has_no_confident_match(self):
        # No samosa in the cleaned data: the pipeline must estimate, not grab a lookalike.
        score, food = food_lookup.find_candidates({"food": "samosa", "other_names": []})[0]
        self.assertLess(score, food_lookup.AUTO_PICK_SCORE, food["name"])

    def test_candidates_mix_indian_and_usda(self):
        sources = [f["source"] for f in candidates("rice")]
        self.assertEqual(sources.count("USDA"), food_lookup.USDA_CANDIDATES)
        self.assertEqual(len(sources) - sources.count("USDA"), food_lookup.INDIAN_CANDIDATES)

    def test_generic_entry_wins_short_name_ties(self):
        # Every "Apples, ..." entry matches "apple"; plain raw apples must come before juices and pies.
        self.assertTrue(food_lookup.search_local("apple", 1, ("USDA",))[0][1]["name"].startswith("Apples, raw"))
        self.assertTrue(food_lookup.search_local("yogurt", 1, ("USDA",))[0][1]["name"].startswith("Yogurt, plain"))


if __name__ == "__main__":
    unittest.main()
