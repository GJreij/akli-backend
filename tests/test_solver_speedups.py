# tests/test_solver_speedups.py
"""
Tests for the solver speed-ups: they must save time without changing answers.

  - the in-process solver reaches the same optimum as CBC, and falls back to it
  - skipping a hopeless tolerance ladder never skips a day that could fit
  - recipes are loaded in one query, and read back the same as one by one

Run from the mealplanner-flask/ directory:

    python -m unittest tests.test_solver_speedups -v
"""

import os
import random
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("SUPABASE_URL", "https://example.supabase.co")
os.environ.setdefault("SUPABASE_KEY", "test-key")

from flask import Flask  # noqa: E402
from pulp import LpInteger, LpMinimize, LpProblem, LpStatus, LpVariable, PULP_CBC_CMD, value  # noqa: E402

from services import lp_solver, mealplan_service as ms  # noqa: E402

MEALS = ("breakfast", "lunch", "snack", "dinner")


def _sub(sid, p, c, f, main=True, mx=None, step=None):
    return {"id": sid, "name": f"sub{sid}", "max_serving": mx, "is_main": main, "is_side_salad": False,
            "serving_step": step,
            "macros": {"kcal": 4.0 * (p + c) + 9.0 * f, "protein": float(p), "carbs": float(c), "fat": float(f)}}


def _random_recipes(rng):
    recipes, sid = {}, 0
    for rid in range(1, 5):
        subs = []
        for n in range(rng.randint(1, 3)):
            sid += 1
            subs.append(_sub(sid, rng.randint(1, 35), rng.randint(0, 45), rng.randint(0, 13), main=(n == 0),
                             mx=rng.choice([None, None, 1, 2, 4]), step=rng.choice([None, None, 0, 1, 0.5])))
        recipes[rid] = subs
    return recipes


def _solve(recipes, target, **kwargs):
    by_meal = {m: {"recipe_id": i + 1, "meal_type": m} for i, m in enumerate(MEALS)}
    with patch.object(ms, "get_recipe_subrecipes", side_effect=lambda rid: [dict(s) for s in recipes[rid]]), \
         patch.object(ms, "get_side_salad_prefs", return_value={"never": False, "disliked": set()}):
        return ms.optimize_subrecipes(by_meal, target, **kwargs)


TARGETS = (
    {"protein_g": 120.0, "carbs_g": 277.0, "fat_g": 48.0, "kcal": 2020.0},
    {"protein_g": 130.0, "carbs_g": 217.0, "fat_g": 51.0, "kcal": 1850.0},
)


@unittest.skipUnless(lp_solver.HIGHS_AVAILABLE, "scipy not installed")
class InProcessSolverTests(unittest.TestCase):
    def _problem(self, upper=10):
        prob = LpProblem("t", LpMinimize)
        x, y = LpVariable("x", 0, upper, cat=LpInteger), LpVariable("y", 0, upper)
        prob += 3 * x + 2 * y
        prob += 2 * x + y >= 7.5
        prob += x - y == 1
        return prob, x

    def test_same_optimum_as_cbc(self):
        a, _ = self._problem()
        b, _ = self._problem()
        a.solve(lp_solver.InProcessSolver())
        b.solve(PULP_CBC_CMD(msg=False))
        self.assertEqual(LpStatus[a.status], "Optimal")
        self.assertAlmostEqual(value(a.objective), value(b.objective), places=6)

    def test_infeasible_is_reported(self):
        prob, _ = self._problem(upper=1)
        prob.solve(lp_solver.InProcessSolver())
        self.assertEqual(LpStatus[prob.status], "Infeasible")

    def test_falls_back_to_cbc(self):
        for broken in ({"return_value": None}, {"side_effect": RuntimeError("boom")}):
            prob, x = self._problem()
            with patch.object(lp_solver.InProcessSolver, "_solve_highs", **broken), \
                 patch.object(lp_solver.logger, "exception"):
                prob.solve(lp_solver.InProcessSolver())
            self.assertEqual(LpStatus[prob.status], "Optimal")
            self.assertAlmostEqual(x.varValue, 3.0)


class LadderSkipTests(unittest.TestCase):
    def test_skip_never_changes_the_answer(self):
        rng = random.Random(7)
        skipped = 0
        real_check = ms._ladder_can_fit
        for _ in range(25):
            recipes = _random_recipes(rng)
            for target in TARGETS:
                verdicts = []

                def spy(*a, **k):
                    verdicts.append(real_check(*a, **k))
                    return verdicts[-1]

                with patch.object(ms, "_ladder_can_fit", side_effect=spy):
                    _, err, totals = _solve(recipes, target)
                with patch.object(ms, "_ladder_can_fit", return_value=True):
                    _, full_err, full_totals = _solve(recipes, target)
                skipped += verdicts.count(False)
                self.assertEqual(totals["tolerance_used"], full_totals["tolerance_used"])
                self.assertAlmostEqual(err or 0.0, full_err or 0.0, places=5)
        self.assertGreater(skipped, 0, "no hopeless day in the sample, so nothing was tested")


class PrefetchTests(unittest.TestCase):
    ROWS = [
        {"recipe_id": 1, "max_serving": None, "is_main": True,
         "subrecipe": {"id": 10, "name": "Rice", "max_serving": 4, "kcal": 88, "protein": 2, "carbs": 19, "fat": 0,
                       "is_side_salad": False, "serving_step": 0}},
        {"recipe_id": 2, "max_serving": 1, "is_main": False,
         "subrecipe": {"id": 11, "name": "Sauce", "max_serving": 3, "kcal": 30, "protein": 1, "carbs": 2, "fat": 2,
                       "is_side_salad": False, "serving_step": None}},
    ]

    def test_one_query_then_cache(self):
        with Flask(__name__).app_context(), \
             patch.object(ms, "fetch_all", return_value=self.ROWS) as fetch, \
             patch.object(ms, "supabase", MagicMock()) as db:
            ms.prefetch_recipe_subrecipes([1, 2, 3, 2])
            ms.prefetch_recipe_subrecipes([1, 2])
            rice, sauce, empty = (ms.get_recipe_subrecipes(r) for r in (1, 2, 3))
            db.table.assert_not_called()
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(rice[0]["max_serving"], 4)       # the subrecipe's own cap
        self.assertEqual(rice[0]["serving_step"], 0)
        self.assertEqual(sauce[0]["max_serving"], 1)      # the recipe's override wins
        self.assertEqual(empty, [])

    def test_no_op_outside_a_request(self):
        with patch.object(ms, "fetch_all") as fetch:
            ms.prefetch_recipe_subrecipes([1])
        fetch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
