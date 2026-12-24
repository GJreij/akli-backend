# tests/test_price_lock.py
"""
A price-lock promo code (discount_type 'price_lock') must charge exactly what
the order cost at the prices stored on the code: same food price, same volume
discount, same free-delivery threshold.

    python -m unittest tests.test_price_lock -v
"""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.test_checkout_minimum_order import _FakeQuery, _make_test_client  # noqa: E402
import services.promo_service as promo_service  # noqa: E402

OLD = {
    "proteing_g_price": 0.072, "carbs_g_price": 0.036, "fat_g_price": 0.048,
    "day_packaging_price": 0, "recipe_packaging_price": 1, "subrecipe_packaging_price": 0,
    "delivery_price": 2, "minimum_order_price": 5, "single_meal_fee": 1,
    "kcal_discount_start_kcal": 1200, "kcal_discount_end_kcal": 3000, "kcal_discount_max_pct": 22,
}
NEW = {**OLD, "proteing_g_price": 0.080, "fat_g_price": 0.055, "single_meal_fee": 1.5, "kcal_discount_max_pct": 15}
CODE = {
    "id": 1, "code": "AKLILOYAL", "is_active": True, "user_id": "u", "discount_type": "price_lock",
    "discount_value": None, "start_date": "2020-01-01", "end_date": "2099-01-31",
    "locked_prices": {**OLD, "free_delivery_from": 25},
}
RULE = {"id": 10, "name": "10 days", "min_order_days": 10, "discount_type": "percentage",
        "discount_value": 10, "stackable_with_promo": True}


def _day(i, kcal, meals):
    p, c, f = kcal * .28 / 4, kcal * .47 / 4, kcal * .25 / 9
    m = {"protein": p / meals, "carbs": c / meals, "fat": f / meals, "kcal": kcal / meals}
    return {"date": f"2027-01-{i:02d}", "totals": {"kcal": kcal, "protein": p, "carbs": c, "fat": f},
            "meals": [{"meal_type": "lunch", "macros": m, "subrecipes": []} for _ in range(meals)]}


def _old_expected(day):
    """The old price of a day, written out independently of the app code."""
    t, n = day["totals"], len(day["meals"])
    disc = 0.22 * min(max((t["kcal"] - 1200) / 1800, 0), 1)
    food = (t["protein"] * .072 + t["carbs"] * .036 + t["fat"] * .048) * (1 - disc) + n + (1 if n == 1 else 0)
    return food, (0 if food >= 25 else 2)


class PriceLockTests(unittest.TestCase):
    def setUp(self):
        self.client = _make_test_client()

    def _run(self, days, code="AKLILOYAL", override=None, promo=CODE, row=NEW):
        def volume(total, n):
            return {"discount_amount": round(total * .1, 2), "rule": RULE} if n >= 10 else {"discount_amount": 0.0, "rule": None}
        router = lambda name: _FakeQuery({"macro_price": [row], "wallet_transactions": []}.get(name, []))
        fee = (2.0, False) if override is None else (override, True)
        with patch("routes.checkout_summary.supabase") as sb, \
             patch("routes.checkout_summary.resolve_delivery_fee_per_day", return_value=fee), \
             patch("routes.checkout_summary.apply_volume_discount", side_effect=volume), \
             patch.object(promo_service, "_pick_applicable_promo", return_value=promo), \
             patch("routes.checkout_summary.log_event"):
            sb.table.side_effect = router
            resp = self.client.post("/checkout_summary", json={
                "user_id": "u", "final_plan": {"days": days}, "promo_code": code})
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        return resp.get_json()["price_breakdown"]

    def _assert_old_price(self, days, volume=1.0):
        bd = self._run(days)
        self.assertEqual(bd["promo_code_status"], "valid")
        expected = sum(_old_expected(d)[0] for d in days) * volume + sum(_old_expected(d)[1] for d in days)
        self.assertAlmostEqual(bd["final_price"], expected, delta=0.011)
        for d, got in zip(days, bd["daily_breakdown"]):
            food, fee = _old_expected(d)
            self.assertAlmostEqual(got["total_price"], food * volume, delta=0.011)
            self.assertEqual(got["delivery_fee"], fee)
        self.assertAlmostEqual(
            bd["total_price_before_discount"] - bd["volume_discount"]["amount"] - bd["promo_discount_amount"],
            bd["final_price_before_delivery"], delta=0.011)
        return bd

    def test_single_meal_full_and_heavy_day_cost_exactly_the_old_price(self):
        for days in ([_day(1, 600, 1)], [_day(1, 1700, 4)], [_day(1, 3000, 4)]):
            self._assert_old_price(days)

    def test_mixed_order_keeps_free_delivery_only_on_big_days(self):
        bd = self._assert_old_price([_day(1, 1500, 4), _day(2, 3000, 4), _day(3, 600, 1)])
        self.assertEqual([d["delivery_fee"] for d in bd["daily_breakdown"]], [2, 0, 2])
        self.assertEqual(bd["delivery"]["minimum_per_day_for_free_delivery"], 25)

    def test_ten_day_discount_still_applies(self):
        self._assert_old_price([_day(i, 1400 + 150 * i, 4) for i in range(1, 11)], volume=0.9)

    def test_address_override_is_still_charged_every_day(self):
        bd = self._run([_day(1, 3000, 4)], override=4.0)
        self.assertEqual(bd["delivery"]["delivery_fee"], 4.0)

    def test_expired_code_and_no_code_pay_the_new_price(self):
        days = [_day(1, 3000, 4)]
        none = self._run(days, code=None)
        expired = self._run(days, promo={**CODE, "end_date": "2020-01-31"})
        self.assertEqual(expired["promo_code_status"], "expired")
        self.assertEqual(expired["final_price"], none["final_price"])
        self.assertEqual(none["delivery"]["delivery_fee"], 2.0)
        self.assertGreater(none["final_price"], self._run(days)["final_price"])

    def test_lock_at_todays_prices_gives_no_discount(self):
        bd = self._run([_day(1, 1700, 4)], row=OLD)
        self.assertEqual(bd["promo_discount_amount"], 0)


if __name__ == "__main__":
    unittest.main()
