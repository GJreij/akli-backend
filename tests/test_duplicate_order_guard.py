from unittest.mock import MagicMock

from services.order_service import OrderService


def _service_returning(plans):
    svc = OrderService.__new__(OrderService)
    q = MagicMock()
    for m in ("table", "select", "eq", "gte", "order"):
        getattr(q, m).return_value = q
    q.execute.return_value.data = plans
    svc.sb = q
    return svc


def test_same_dates_returns_existing_order():
    svc = _service_returning([{"id": 477, "meal_plan_day": [
        {"date": "2026-12-08"}, {"date": "2026-12-09"}, {"date": "2026-12-10"}, {"date": "2026-12-11"}]}])
    assert svc._find_recent_duplicate_order("u", ["2026-12-11", "2026-12-08", "2026-12-09", "2026-12-10"]) == 477


def test_different_dates_is_not_duplicate():
    svc = _service_returning([{"id": 477, "meal_plan_day": [{"date": "2026-12-08"}]}])
    assert svc._find_recent_duplicate_order("u", ["2026-12-08", "2026-12-09"]) is None


def test_lookup_failure_lets_order_through():
    svc = OrderService.__new__(OrderService)
    svc.sb = MagicMock()
    svc.sb.table.side_effect = RuntimeError("down")
    assert svc._find_recent_duplicate_order("u", ["2026-12-08"]) is None
