"""
Side salad notes on the packaging board (packaging_service.get_packaging_view).

  - a client's note shows on that salad, in that client's bag only
  - a note on another salad than the one packed is not shown
  - the kitchen's instruction shows only while it matches the current note

    python -m unittest tests.test_packaging_salad_notes -v
"""

import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("SUPABASE_URL", "https://example.supabase.co")
os.environ.setdefault("SUPABASE_KEY", "test-key")

from services import packaging_service  # noqa: E402

FATTOUSH, MALFOUF, CHICKEN = 158, 159, 46


class _Query:
    def __init__(self, rows):
        self.rows, self.negate = rows, False

    @property
    def not_(self):
        self.negate = True
        return self

    def _keep(self, fn):
        self.rows = [r for r in self.rows if fn(r)]
        return self

    def select(self, *_): return self
    def order(self, *_): return self
    def gte(self, col, v): return self._keep(lambda r: r[col] >= v)
    def lte(self, col, v): return self._keep(lambda r: r[col] <= v)
    def in_(self, col, vals): return self._keep(lambda r: r.get(col) in vals)

    def is_(self, col, _none):
        negate, self.negate = self.negate, False
        return self._keep(lambda r: (r.get(col) is None) != negate)

    def range(self, lo, hi):
        self.rows = self.rows[lo:hi + 1]
        return self

    def execute(self):
        return type("Res", (), {"data": self.rows})()


class _Supabase:
    def __init__(self, tables): self.tables = tables
    def table(self, name): return _Query(list(self.tables.get(name, [])))


def _tables(notes, handling=()):
    clients = ["u1", "u2"]
    return {
        "deliveries": [{"id": i, "delivery_date": "2026-12-25", "delivery_slot_id": 1, "user_id": u, "needs_cutlery": False}
                       for i, u in enumerate(clients)],
        "delivery_slots": [{"id": 1, "start_time": "18:00", "end_time": "21:00"}],
        "user": [{"id": u, "name": u, "last_name": ""} for u in clients],
        "meal_plan_day": [{"id": 10 + i, "delivery_id": i, "status": "active", "date": "2026-12-26"} for i in range(2)],
        "meal_plan_day_recipe": [{"id": 20 + i, "meal_plan_day_id": 10 + i, "recipe_id": 7, "meal_type": "lunch"} for i in range(2)],
        "recipe": [{"id": 7, "name": "Tawouk"}],
        "meal_plan_day_recipe_serving": [
            {"id": 30 + 2 * i + j, "meal_plan_day_recipe_id": 20 + i, "subrecipe_id": sid, "recipe_subrecipe_serving_calculated": 1}
            for i in range(2) for j, sid in enumerate((CHICKEN, FATTOUSH))],
        "recipe_subrecipe": [{"id": 1, "recipe_id": 7, "subrecipe_id": CHICKEN}, {"id": 2, "recipe_id": 7, "subrecipe_id": FATTOUSH}],
        "subrecipe": [{"id": CHICKEN, "name": "Chicken", "is_side_salad": False}, {"id": FATTOUSH, "name": "Fattoush", "is_side_salad": True}],
        "user_side_salad_preference": [dict(n, id=i) for i, n in enumerate(notes)],
        "kitchen_comment_handling": [dict(h, id=i) for i, h in enumerate(handling)],
    }


def _notes_by_client(tables):
    with patch.object(packaging_service, "supabase", _Supabase(tables)):
        day = packaging_service.get_packaging_view("2026-12-25", "2026-12-25")[0]
    return {c["name"]: {s["subrecipe_name"]: s["salad_note"] for r in c["recipes"] for s in r["subrecipes"]}
            for c in day["slots"][0]["clients"]}


class PackagingSaladNotesTest(unittest.TestCase):

    def test_note_on_packed_salad_for_that_client_only(self):
        out = _notes_by_client(_tables([{"user_id": "u1", "subrecipe_id": FATTOUSH, "comment": " No onion "}]))
        self.assertEqual(out["u1"], {"Chicken": None, "Fattoush": {"comment": "No onion", "instruction": None}})
        self.assertEqual(out["u2"], {"Chicken": None, "Fattoush": None})

    def test_note_on_another_salad_blank_or_missing_is_not_shown(self):
        out = _notes_by_client(_tables([
            {"user_id": "u1", "subrecipe_id": MALFOUF, "comment": "No garlic"},
            {"user_id": "u1", "subrecipe_id": FATTOUSH, "comment": "  "},
            {"user_id": "u2", "subrecipe_id": FATTOUSH, "comment": None},
        ]))
        self.assertIsNone(out["u1"]["Fattoush"])
        self.assertIsNone(out["u2"]["Fattoush"])

    def test_instruction_only_for_the_current_note(self):
        notes = [{"user_id": u, "subrecipe_id": FATTOUSH, "comment": "No onion"} for u in ("u1", "u2")]
        out = _notes_by_client(_tables(notes, [
            {"user_id": "u1", "subrecipe_id": FATTOUSH, "comment": "No onion", "instruction": "Separate bowl"},
            {"user_id": "u2", "subrecipe_id": FATTOUSH, "comment": "Old note", "instruction": "Extra lemon"},
        ]))
        self.assertEqual(out["u1"]["Fattoush"]["instruction"], "Separate bowl")
        self.assertIsNone(out["u2"]["Fattoush"]["instruction"])


if __name__ == "__main__":
    unittest.main()
