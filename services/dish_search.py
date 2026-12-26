# services/dish_search.py
"""
Finds better dishes for a day whose macros don't fit the client's target.

Portions alone can't always reach a target: a carb-heavy, low-fat diet simply
doesn't fit some dish combinations. When a day lands off target this looks for
other dishes on that day's menu that do fit:

  1. score every allowed one-dish change with a tiny, fast LP (servings free
     to be any amount), then change further dishes from the best of those, up
     to MAX_CHANGES dishes;
  2. run the real solver on the few best and keep the best real result.

It only ever returns a day that is better than the one it was given, and stops
at its deadline with the best found so far.

Never offered: dishes the client excluded, dishes already on this day, and
yesterday's dishes. Disliked dishes, repeats, and dishes the kitchen isn't
already cooking that day have to earn their place (see *_PENALTY).
"""

import logging
import time
from typing import Any, Dict, List, Tuple

from services.mealplan_service import (
    MAIN_RATIO,
    RELAXED_BREAKFAST_MAX_PCT,
    RELAXED_DINNER_LUNCH_DIFF_PCT,
    RELAXED_SNACK_MAX_PCT,
    get_meal_subrecipes,
    get_side_salad_prefs,
    optimize_subrecipes,
)

try:
    import numpy as np
    from scipy.optimize import linprog
    AVAILABLE = True
except ImportError:  # pragma: no cover - depends on the environment
    AVAILABLE = False

logger = logging.getLogger(__name__)

# (day_totals key, macro_target key)
_KEYS = (("kcal", "kcal"), ("protein", "protein_g"), ("carbs", "carbs_g"), ("fat", "fat_g"))

# Search a day when any of these is missed by more than this fraction.
TRIGGER = {"kcal": 0.05, "protein": 0.15, "carbs": 0.10, "fat": 0.20}
# How much each miss counts when comparing days. Calories and carbs lead.
WEIGHTS = {"kcal": 1.5, "protein": 1.0, "carbs": 1.5, "fat": 0.7}

MAX_CHANGES = 3     # dishes that may change on one day
BEAM = 5            # best partial answers extended with one more change
FULL_SOLVES = 4     # candidates checked with the real solver
MIN_GAIN = 0.03     # a new day must beat the old one by at least this score

REPEAT_PENALTY = 0.05       # per time the dish is already in this plan
DISLIKE_PENALTY = 0.15
LIKE_BONUS = 0.08           # a liked dish is only replaced for a clear gain
NOT_COOKED_PENALTY = 0.08   # nobody else has it that day: a new pot

_KCAL_BAND = 0.08


def miss(totals: Dict[str, float], target: Dict[str, float]) -> Dict[str, float]:
    return {
        k: (abs(totals.get(k, 0) - target[t]) / target[t] if (target.get(t) or 0) > 0 else 0.0)
        for k, t in _KEYS
    }


def off_target(totals, target) -> bool:
    m = miss(totals, target)
    return any(m[k] > TRIGGER[k] for k in TRIGGER)


def score(totals, target) -> float:
    m = miss(totals, target)
    return sum(WEIGHTS[k] * m[k] for k in WEIGHTS)


class _Dish:
    """One recipe as arrays: macros and limits per item, plus the
    main/side serving rules as rows of `rules @ servings <= 0`."""

    def __init__(self, subs: List[Dict[str, Any]]):
        self.macros = np.array([[s["macros"][k] for k, _ in _KEYS] for s in subs], dtype=float).reshape(len(subs), 4)
        self.bounds = []
        for s in subs:
            step = s.get("serving_step")
            low = 0.5 if (step is None or float(step) <= 0) else float(step)
            cap = s.get("max_serving")
            self.bounds.append((low, None if cap is None else max(float(int(cap)), low)))
        rules = []
        mains = [i for i, s in enumerate(subs) if s.get("is_main")]
        for a in mains:
            for b in range(len(subs)):
                if a == b:
                    continue
                row = np.zeros(len(subs))
                if b in mains:
                    row[a], row[b] = 1.0, -MAIN_RATIO
                else:
                    row[a], row[b] = -1.0, 1.0
                rules.append(row)
        self.rules = np.array(rules).reshape(len(rules), len(subs))


def _estimate(day: Dict[str, _Dish], target: Dict[str, float]) -> float:
    """Best score these dishes could reach with free portions. inf = the
    dishes can't make a sensible day at all. `day` is keyed by meal type."""
    types = list(day)
    sizes = [len(day[t].macros) for t in types]
    n = sum(sizes)
    macros = np.concatenate([day[t].macros for t in types])
    goals = np.array([max(float(target.get(t) or 0.0), 1.0) for _, t in _KEYS])

    rows: List[Any] = []
    rhs: List[float] = []

    def add(row, limit):
        rows.append(np.concatenate([row, np.zeros(4)]))
        rhs.append(limit)

    kcal = macros[:, 0]
    by_type, start = {}, 0
    for t, size in zip(types, sizes):
        part = np.zeros(n)
        part[start:start + size] = kcal[start:start + size]
        by_type[t] = part
        for rule in day[t].rules:
            row = np.zeros(n)
            row[start:start + size] = rule
            add(row, 0.0)
        start += size

    for k in range(4):  # |total - goal| <= dev, as a fraction of the goal
        scaled = macros[:, k] / goals[k]
        dev = np.zeros(4)
        dev[k] = -1.0
        rows.append(np.concatenate([scaled, dev]))
        rhs.append(1.0)
        rows.append(np.concatenate([-scaled, dev]))
        rhs.append(-1.0)
    add(kcal, (1 + _KCAL_BAND) * goals[0])
    add(-kcal, -(1 - _KCAL_BAND) * goals[0])

    b, l, d, s = (by_type.get(t) for t in ("breakfast", "lunch", "dinner", "snack"))
    if s is not None:
        add(s - RELAXED_SNACK_MAX_PCT * kcal, 0.0)
        for other in (l, d):
            if other is not None:
                add(s - other, 0.0)
    if b is not None:
        add(b - RELAXED_BREAKFAST_MAX_PCT * kcal, 0.0)
    if l is not None and d is not None:
        add(d - (1 + RELAXED_DINNER_LUNCH_DIFF_PCT) * l, 0.0)
        add(l - (1 + RELAXED_DINNER_LUNCH_DIFF_PCT) * d, 0.0)
        if b is not None:  # breakfast must stay below the bigger of the two
            share = (1 + RELAXED_DINNER_LUNCH_DIFF_PCT) / (2 + RELAXED_DINNER_LUNCH_DIFF_PCT)
            add(b - share * (l + d), 0.0)

    result = linprog(
        np.concatenate([np.zeros(n), [WEIGHTS[k] for k, _ in _KEYS]]),
        A_ub=np.array(rows), b_ub=np.array(rhs),
        bounds=[x for t in types for x in day[t].bounds] + [(0, None)] * 4,
        method="highs-ds", options={"presolve": False},
    )
    return float(result.fun) if result.status == 0 else float("inf")


def can_search(recipes_by_meal: Dict[str, dict]) -> bool:
    """Days with at least two meals, one of each type. Others keep the simple
    repair in daily_menu_service."""
    types = [info["meal_type"] for info in recipes_by_meal.values()]
    return AVAILABLE and len(types) >= 2 and len(set(types)) == len(types)


def improve_day(
    recipes_by_meal: Dict[str, dict],
    day_totals: Dict[str, Any],
    macro_target: Dict[str, float],
    allowed_ids_today: set,
    eligible_by_meal_type: Dict[str, List[int]],
    recipe_lookup: Dict[int, dict],
    user_prefs: Dict[int, dict],
    plan_counts: Dict[int, int],
    previous_day_recipes: set,
    batch_counts: Dict[int, int],
    user_id: str | None = None,
    deadline: float | None = None,
) -> Tuple[Dict[str, dict], Dict[str, Any], List[str], List[Dict] | None, float | None]:
    """Returns (recipes_by_meal, day_totals, changed_meal_keys, subs, error).
    changed_meal_keys is empty, and subs/error None, when nothing better was
    found. deadline is a time.monotonic() value."""
    unchanged = (recipes_by_meal, day_totals, [], None, None)
    types = [info["meal_type"] for info in recipes_by_meal.values()]
    if not can_search(recipes_by_meal) or not off_target(day_totals, macro_target):
        return unchanged

    def out_of_time():
        return deadline is not None and time.monotonic() >= deadline

    side_prefs = get_side_salad_prefs(user_id)
    dishes: Dict[int, _Dish | None] = {}

    def dish(rid):
        if rid not in dishes:
            subs = get_meal_subrecipes(rid, side_prefs)
            dishes[rid] = _Dish(subs) if subs else None
        return dishes[rid]

    def penalty(rid):
        return (
            REPEAT_PENALTY * plan_counts.get(rid, 0)
            + (DISLIKE_PENALTY if (user_prefs.get(rid) or {}).get("dislike") else 0.0)
            - (LIKE_BONUS if (user_prefs.get(rid) or {}).get("like") else 0.0)
            + (NOT_COOKED_PENALTY if batch_counts.get(rid, 0) < 1 else 0.0)
        )

    key_of = {info["meal_type"]: mk for mk, info in recipes_by_meal.items()}
    original = {info["meal_type"]: info["recipe_id"] for info in recipes_by_meal.values()}
    if any(dish(rid) is None for rid in original.values()):
        return unchanged
    options = {
        t: [
            rid for rid in eligible_by_meal_type.get(t, [])
            if rid in allowed_ids_today and rid not in previous_day_recipes
            and not (user_prefs.get(rid) or {}).get("dont_include")
            and rid in recipe_lookup
        ]
        for t in types
    }

    def day_penalty(day):
        return sum(penalty(rid) for rid in day.values())

    seen = {tuple(original[t] for t in types)}
    ranked: List[Tuple[float, Tuple[int, ...], dict]] = []
    frontier = [original]
    for _ in range(MAX_CHANGES):
        found = []
        for base in frontier:
            for t in types:
                if base[t] != original[t]:
                    continue  # already changed
                for rid in options[t]:
                    if rid in base.values():
                        continue
                    day = {**base, t: rid}
                    ident = tuple(day[x] for x in types)
                    if ident in seen or dish(rid) is None:
                        continue
                    if out_of_time():
                        break
                    seen.add(ident)
                    estimate = _estimate({x: dish(day[x]) for x in types}, macro_target)
                    if estimate != float("inf"):
                        found.append((estimate + day_penalty(day), ident, day))
        found.sort(key=lambda f: f[:2])
        ranked += found[:max(BEAM, FULL_SOLVES)]
        frontier = [f[2] for f in found[:BEAM]]
        if out_of_time() or not frontier:
            break
    ranked.sort(key=lambda f: f[:2])

    best = unchanged
    best_score = score(day_totals, macro_target) + day_penalty(original) - MIN_GAIN
    for n, (_, _, day) in enumerate(ranked[:FULL_SOLVES]):
        if n and out_of_time():  # always check the top one, or the search was for nothing
            break
        candidate = dict(recipes_by_meal)
        changed = []
        for t in types:
            if day[t] != original[t]:
                mk, recipe = key_of[t], recipe_lookup[day[t]]
                candidate[mk] = {**recipes_by_meal[mk], "recipe_id": day[t],
                                 "recipe_name": recipe.get("name"), "photo": recipe.get("photo")}
                changed.append(mk)
        subs, error, totals = optimize_subrecipes(candidate, macro_target, user_id=user_id)
        real = score(totals, macro_target) + day_penalty(day)
        if real < best_score:
            best, best_score = (candidate, totals, changed, subs, error), real
    return best
