"""
side_step_study.py — 2026-12-04

Question (user): portioning sides and add-ons in 0.25 / 0.5 / 1.25 steps is
painful. What happens if
  (a) side salads and add-ons (sauces, dips, fruit, toppings…) only come in
      whole servings (1, 2, 3 … up to max), and
  (b) things weighed out of a pot (rice, pasta, mash, minced/shredded
      protein) can be ANY amount (1.13 serving)?

Uses the real services/mealplan_service.py with its new per-subrecipe
`serving_step` override (NULL = current behaviour, >0 = multiples of that
step, 0 = open). Read-only: steps are injected into the in-memory fixture,
nothing is written to the database.

Days: every real client day in data/real_orders_days_2026-11-10.json.

Usage:
    venv/Scripts/python.exe scripts/solver_study/side_step_study.py [--limit N]
"""

import argparse
import json
import os
import statistics
import sys
import time
from collections import Counter

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO_ROOT)
from services import mealplan_service as prod  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from run_study import classify_mode, culinary_adherence  # noqa: E402

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
DAYS_PATH = os.path.join(DATA_DIR, "real_orders_days_2026-11-10.json")
FIXTURE_PATH = os.path.join(DATA_DIR, "real_orders_fixture_2026-11-10.json")
OUT_PATH = os.path.join(DATA_DIR, os.environ.get("STUDY_OUT", "side_step_study_2026-12-04.json"))

SIDE_SALADS = {44, 158, 159, 160, 161}
FLEXIBLE = {24, 29, 32, 34, 46, 49, 52, 60, 61, 65, 68, 75, 81, 95, 96, 98, 101, 102, 103, 108, 109, 111, 112,
            125, 126, 130, 142, 143, 144, 150, 151, 152, 153, 162, 163}
# Weighed out of a pot (from the 2026-11-10 continuous study).
OPEN = {68, 162, 134, 53, 81, 52, 106, 103, 153, 61, 112, 47, 163,
        46, 122, 49, 125, 126, 127, 104, 152, 72, 135, 101, 110, 84, 142, 151, 79, 96}

_state = {"attempts": 0}
_orig_solve = prod._solve_lp_once


def _counting(*a, **k):
    _state["attempts"] += 1
    return _orig_solve(*a, **k)


prod._solve_lp_once = _counting


def build_steps(fixture, variant):
    """subrecipe id -> serving_step for this variant."""
    ever_main = {s["id"] for subs in fixture["subs_by_recipe"].values() for s in subs if s.get("is_main")}
    all_ids = {s["id"] for subs in fixture["subs_by_recipe"].values() for s in subs}
    addons = {i for i in all_ids if i not in ever_main and i not in FLEXIBLE and i not in OPEN}
    steps = {}
    if variant in ("salads_whole", "addons_whole", "salads_whole_open", "addons_whole_open"):
        steps.update({i: 1.0 for i in SIDE_SALADS})
    if variant in ("addons_whole", "addons_whole_open"):
        steps.update({i: 1.0 for i in addons})
    if variant in ("open_only", "salads_whole_open", "addons_whole_open"):
        steps.update({i: 0.0 for i in OPEN})
    return steps


def wire_fixture(fixture, steps):
    subs_by_recipe = {int(k): v for k, v in fixture["subs_by_recipe"].items()}

    def get_subs(rid):
        out = []
        for s in subs_by_recipe.get(rid, []):
            d = dict(s)
            d["is_side_salad"] = d["id"] in SIDE_SALADS
            d["serving_step"] = steps.get(d["id"])
            out.append(d)
        return out

    prod.get_recipe_subrecipes = get_subs
    prod._get_house_salad = lambda: None  # fixture days keep their own salad


def dev(a, t):
    return (a - t) / t * 100 if t else 0.0


def solve_day(day, steps):
    target = day["target"]
    _state["attempts"] = 0
    t0 = time.perf_counter()
    subs, _loss, totals = prod.optimize_subrecipes(dict(day["recipes_by_meal"]), dict(target))
    wall = (time.perf_counter() - t0) * 1000
    act = {k: sum(r["macros"][k] for r in subs) for k in ("kcal", "protein", "carbs", "fat")}
    addon_servings = [r["servings"] for r in subs if steps.get(r["subrecipe_id"]) == 1.0]
    all_side = [r["servings"] for r in subs if r["subrecipe_id"] in SIDE_SALADS]
    fractional_sides = sum(1 for r in subs if (r["subrecipe_id"] not in OPEN) and abs(r["servings"] - round(r["servings"])) > 1e-6
                           and (r["subrecipe_id"] in SIDE_SALADS or steps.get(r["subrecipe_id"]) == 1.0 or
                                (r["subrecipe_id"] not in FLEXIBLE)))
    return {
        "day_id": day["day_id"], "wall_ms": round(wall, 2), "attempts": _state["attempts"],
        "mode": classify_mode(totals),
        "dev": {"kcal": dev(act["kcal"], target["kcal"]), "protein": dev(act["protein"], target["protein_g"]),
                "carbs": dev(act["carbs"], target["carbs_g"]), "fat": dev(act["fat"], target["fat_g"])},
        "adherent": culinary_adherence(subs),
        "n_items": len(subs),
        "fractional_addon_items": fractional_sides,
        "side_servings": all_side,
        "addon_servings": addon_servings,
        "servings": {f'{r["meal_name"]}:{r["subrecipe_id"]}': r["servings"] for r in subs},
    }


def pctl(xs, p):
    xs = sorted(xs)
    if not xs:
        return 0.0
    k = (len(xs) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def summarize(name, rs):
    n = len(rs)
    walls = [r["wall_ms"] for r in rs]
    absdev = {m: [abs(r["dev"][m]) for r in rs] for m in ("kcal", "protein", "carbs", "fat")}
    worst = [max(abs(v) for v in r["dev"].values()) for r in rs]
    modes = Counter(r["mode"] for r in rs)
    sides = [s for r in rs for s in r["side_servings"]]
    return {
        "variant": name, "n": n,
        "wall_p50": pctl(walls, .5), "wall_p95": pctl(walls, .95), "wall_max": max(walls),
        **{f"mae_{m}": statistics.mean(v) for m, v in absdev.items()},
        "worst_macro_mean": statistics.mean(worst),
        "within5_all": sum(w <= 5 for w in worst) / n * 100,
        "within10_all": sum(w <= 10 for w in worst) / n * 100,
        "fallback_pct": sum(modes.get(k, 0) for k in ("safety_net", "best_effort_lp", "safe_fallback", "single_meal_kcal_only")) / n * 100,
        "breaches": sum(not r["adherent"] for r in rs),
        "fractional_addon_items_per_day": statistics.mean(r["fractional_addon_items"] for r in rs),
        "side_salads": len(sides),
        "side_salads_fractional_pct": (sum(abs(s - round(s)) > 1e-6 for s in sides) / len(sides) * 100) if sides else 0,
        "side_salad_servings": dict(Counter(round(s, 2) for s in sides)),
        "modes": dict(modes),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int)
    ap.add_argument("--variants", default="baseline,salads_whole,addons_whole,open_only,salads_whole_open,addons_whole_open")
    args = ap.parse_args()
    days = json.load(open(DAYS_PATH, encoding="utf-8"))["days"]
    if args.limit:
        days = days[: args.limit]
    fixture = json.load(open(FIXTURE_PATH, encoding="utf-8"))

    results, summary = {}, []
    for v in args.variants.split(","):
        steps = build_steps(fixture, v)
        wire_fixture(fixture, steps)
        t0 = time.perf_counter()
        results[v] = [solve_day(d, steps) for d in days]
        summary.append(summarize(v, results[v]))
        print(f"{v:<18} {len(days)} days in {time.perf_counter() - t0:.1f}s", flush=True)

    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump({"n_days": len(days), "summary": summary, "results": results}, f, indent=1)
    for s in summary:
        print(json.dumps({k: (round(v, 2) if isinstance(v, float) else v) for k, v in s.items()}))


if __name__ == "__main__":
    main()
