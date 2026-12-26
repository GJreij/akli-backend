# tests/test_dish_search.py
"""
Tests for the dish search on days that miss the client's target.

Run from the mealplanner-flask/ directory:

    python -m unittest tests.test_dish_search -v
"""

import os
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("SUPABASE_URL", "https://example.supabase.co")
os.environ.setdefault("SUPABASE_KEY", "test-key")

from services import dish_search as ds, mealplan_service as ms  # noqa: E402

TARGET = {"kcal": 2020.0, "protein_g": 120.0, "carbs_g": 277.0, "fat_g": 48.0}
MEALS = ("breakfast", "lunch", "snack", "dinner")


def _sub(sid, p, c, f, main=False, mx=None):
    return {"id": sid, "name": f"s{sid}", "max_serving": mx, "is_main": main, "is_side_salad": False,
            "serving_step": None,
            "macros": {"kcal": 4.0 * (p + c) + 9.0 * f, "protein": float(p), "carbs": float(c), "fat": float(f)}}


def _fatty(rid):
    return [_sub(rid * 10, 22, 3, 16, main=True, mx=4), _sub(rid * 10 + 1, 2, 10, 4, mx=2)]


def _carby(rid):
    return [_sub(rid * 10, 20, 2, 5, main=True), _sub(rid * 10 + 1, 2, 24, 1)]


# 1-4 are the day's dishes; 5-8 are better ones, one per meal type.
RECIPES = {
    1: [_sub(10, 6, 14, 10, main=True, mx=3)], 2: _fatty(2), 3: [_sub(30, 4, 6, 9, main=True, mx=2)], 4: _fatty(4),
    5: [_sub(50, 9, 30, 4, main=True, mx=3)], 6: _carby(6), 7: [_sub(70, 5, 22, 3, main=True, mx=2)], 8: _carby(8),
}
ELIGIBLE = {"breakfast": [1, 5], "lunch": [2, 6], "snack": [3, 7], "dinner": [4, 8]}
LOOKUP = {rid: {"id": rid, "name": f"dish {rid}", "photo": None} for rid in RECIPES}


@unittest.skipUnless(ds.AVAILABLE, "scipy not installed")
class DishSearchTests(unittest.TestCase):
    def setUp(self):
        def subs(rid, *_a, **_k):
            return [dict(s) for s in RECIPES[rid]]

        prefs = {"never": False, "disliked": set()}
        for target, kwargs in (
            ((ms, "get_recipe_subrecipes"), {"side_effect": subs}),
            ((ms, "get_side_salad_prefs"), {"return_value": prefs}),
            ((ds, "get_side_salad_prefs"), {"return_value": prefs}),
        ):
            p = patch.object(*target, **kwargs)
            p.start()
            self.addCleanup(p.stop)
        self.day = {m: {"recipe_id": i + 1, "meal_key": m, "meal_type": m, "recipe_name": f"dish {i + 1}", "photo": None}
                    for i, m in enumerate(MEALS)}
        _, _, self.totals = ms.optimize_subrecipes(self.day, TARGET)

    def _improve(self, day=None, totals=None, **over):
        kwargs = dict(
            allowed_ids_today=set(RECIPES), eligible_by_meal_type=ELIGIBLE, recipe_lookup=LOOKUP, user_prefs={},
            plan_counts={}, previous_day_recipes=set(), batch_counts={rid: 1 for rid in RECIPES},
        )
        kwargs.update(over)
        return ds.improve_day(day or self.day, totals or self.totals, TARGET, **kwargs)

    def _ids(self, day):
        return {info["recipe_id"] for info in day.values()}

    def test_finds_a_closer_day(self):
        self.assertTrue(ds.off_target(self.totals, TARGET))
        day, totals, changed, subs, _ = self._improve()
        self.assertTrue(changed)
        self.assertLessEqual(len(changed), ds.MAX_CHANGES)
        self.assertLess(ds.score(totals, TARGET), ds.score(self.totals, TARGET))
        self.assertLess(ds.miss(totals, TARGET)["carbs"], ds.miss(self.totals, TARGET)["carbs"])
        expected = {s["id"] for rid in self._ids(day) for s in RECIPES[rid]}
        self.assertEqual({s["subrecipe_id"] for s in subs}, expected, "portions must match the new dishes")
        self.assertEqual(self._ids(self.day), {1, 2, 3, 4}, "the original day must not be modified")

    def test_never_offers_forbidden_dishes(self):
        cases = {
            "excluded": {"user_prefs": {r: {"dont_include": True} for r in (6, 8)}},
            "yesterday": {"previous_day_recipes": {6, 8}},
            "not on the menu": {"allowed_ids_today": {1, 2, 3, 4, 5, 7}},
        }
        for name, over in cases.items():
            with self.subTest(name):
                self.assertFalse(self._ids(self._improve(**over)[0]) & {6, 8})

    def test_day_on_target_is_left_alone(self):
        on_target = {k: TARGET[t] for k, t in ds._KEYS}
        with patch.object(ds, "_estimate") as estimate:
            self.assertEqual(self._improve(totals=on_target)[2], [])
        estimate.assert_not_called()

    def test_stops_at_the_deadline(self):
        with patch.object(ds, "_estimate") as estimate:
            self.assertEqual(self._improve(deadline=time.monotonic() - 1)[2], [])
        estimate.assert_not_called()

    def test_two_meals_of_one_type_are_not_searched(self):
        day = {**self.day, "snack_2": {**self.day["snack"], "meal_key": "snack_2", "recipe_id": 7}}
        self.assertFalse(ds.can_search(day))
        self.assertEqual(self._improve(day=day)[2], [])


class SafetyNetTests(unittest.TestCase):
    def test_calories_come_before_macros(self):
        """Fatty dishes and a low-fat target: macros can't fit, but the
        calories can, so the day must not be cut down to protect fat."""
        with patch.object(ms, "get_recipe_subrecipes", side_effect=lambda rid: [dict(s) for s in RECIPES[rid]]), \
             patch.object(ms, "get_side_salad_prefs", return_value={"never": False, "disliked": set()}):
            day = {m: {"recipe_id": r, "meal_type": m} for m, r in zip(MEALS, (5, 6, 7, 4))}
            _, _, totals = ms.optimize_subrecipes(day, {**TARGET, "fat_g": 25.0})
        self.assertGreaterEqual(totals["kcal"], TARGET["kcal"] * 0.90)


if __name__ == "__main__":
    unittest.main()
