"""Shared nutrition metrics, preset tags, range filters, and sorting helpers.

Used by ``doxtr-theme-saffron`` (build-time catalog enrichment and HTML card
attributes) and ``openrecipe-kitchen`` (Library, Discover, and REST API parity).
"""

from __future__ import annotations

from typing import Any, Iterable

DEFAULT_NUTRITION_BASIS: str = "100g"

NUTRITION_PRESETS: tuple[dict[str, str], ...] = (
    {
        "key": "high-protein",
        "label_key": "finder.nutr_high_protein",
        "tip_key": "finder.nutr_high_protein_tip",
        "macro": "protein",
    },
    {
        "key": "low-carb",
        "label_key": "finder.nutr_low_carb",
        "tip_key": "finder.nutr_low_carb_tip",
        "macro": "carbs",
    },
    {
        "key": "high-carb",
        "label_key": "finder.nutr_high_carb",
        "tip_key": "finder.nutr_high_carb_tip",
        "macro": "carbs",
    },
    {
        "key": "low-fat",
        "label_key": "finder.nutr_low_fat",
        "tip_key": "finder.nutr_low_fat_tip",
        "macro": "fat",
    },
    {
        "key": "low-calorie",
        "label_key": "finder.nutr_low_calorie",
        "tip_key": "finder.nutr_low_calorie_tip",
        "macro": "calories",
    },
    {
        "key": "high-fiber",
        "label_key": "finder.nutr_high_fiber",
        "tip_key": "finder.nutr_high_fiber_tip",
        "macro": "fiber",
    },
)

NUTRITION_PRESET_KEYS: tuple[str, ...] = tuple(p["key"] for p in NUTRITION_PRESETS)

NUTRITION_SORT_MODES: tuple[str, ...] = (
    "protein_desc",
    "protein_asc",
    "carbs_asc",
    "carbs_desc",
    "calories_asc",
    "calories_desc",
    "fat_asc",
    "fat_desc",
    "fiber_desc",
)

_FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "calories": ("calories",),
    "protein": ("proteinContent", "protein"),
    "carbs": ("carbohydrateContent", "carbs"),
    "fat": ("fatContent", "fat"),
    "fiber": ("fiberContent", "fiber"),
    "sodium": ("sodiumContent", "sodium"),
}

_PRESET_TO_MACRO: dict[str, str] = {p["key"]: p["macro"] for p in NUTRITION_PRESETS}


def _to_float_or_none(val: Any) -> float | None:
    if val is None or val == "" or isinstance(val, bool):
        return None
    try:
        num = float(str(val).replace(",", "."))
    except (TypeError, ValueError):
        return None
    if num != num or num in (float("inf"), float("-inf")):
        return None
    return num if num >= 0 else None


def _extract_bucket(raw: Any) -> dict[str, float | None]:
    src = raw if isinstance(raw, dict) else {}
    out: dict[str, float | None] = {}
    for short_key, aliases in _FIELD_ALIASES.items():
        val: float | None = None
        for ak in aliases:
            if ak in src:
                val = _to_float_or_none(src.get(ak))
                if val is not None:
                    break
        out[short_key] = val
    return out


def _macro_kcal_sum(bucket: dict[str, float | None]) -> float:
    p = bucket.get("protein") or 0.0
    c = bucket.get("carbs") or 0.0
    f = bucket.get("fat") or 0.0
    return (p * 4.0) + (c * 4.0) + (f * 9.0)


def compute_nutrition_metrics(summary: dict[str, Any] | None) -> dict[str, Any]:
    """Derive normalized per-serving, per-100g, energy %, and preset tags.

    Accepts both enriched v2 summaries (with ``per_100g`` and ``macro_pct``) and
    legacy ``catalog.json`` summaries that contain only ``per_serving``.
    """
    src = summary if isinstance(summary, dict) else {}
    per_serving = _extract_bucket(src.get("per_serving"))
    per_100g = _extract_bucket(src.get("per_100g"))

    p100_has_energy = (
        (per_100g["calories"] is not None and per_100g["calories"] > 0)
        or _macro_kcal_sum(per_100g) > 0
    )
    ref = per_100g if p100_has_energy else per_serving

    ref_cal = ref.get("calories")
    ref_macro_sum = _macro_kcal_sum(ref)
    denom = ref_cal if (ref_cal is not None and ref_cal > 0) else ref_macro_sum

    macro_pct: dict[str, float | None] = {"protein": None, "carbs": None, "fat": None}
    if denom > 0:
        if ref.get("protein") is not None:
            macro_pct["protein"] = round(min(100.0, max(0.0, (ref["protein"] * 4.0) / denom * 100.0)), 1)
        if ref.get("carbs") is not None:
            macro_pct["carbs"] = round(min(100.0, max(0.0, (ref["carbs"] * 4.0) / denom * 100.0)), 1)
        if ref.get("fat") is not None:
            macro_pct["fat"] = round(min(100.0, max(0.0, (ref["fat"] * 9.0) / denom * 100.0)), 1)

    fiber_per_100kcal: float | None = None
    if per_100g.get("fiber") is not None and per_100g.get("calories") and per_100g["calories"] > 0:
        fiber_per_100kcal = round(per_100g["fiber"] / per_100g["calories"] * 100.0, 2)
    elif per_serving.get("fiber") is not None and per_serving.get("calories") and per_serving["calories"] > 0:
        fiber_per_100kcal = round(per_serving["fiber"] / per_serving["calories"] * 100.0, 2)

    p_pct = macro_pct["protein"]
    c_pct = macro_pct["carbs"]
    f_pct = macro_pct["fat"]
    p_100 = per_100g["protein"]
    c_100 = per_100g["carbs"]
    f_100 = per_100g["fat"]
    cal_100 = per_100g["calories"]
    cal_srv = per_serving["calories"]
    fib_100 = per_100g["fiber"]

    presets: list[str] = []
    # Evaluate presets strictly on per-100g values when present so whole loaves,
    # single cookies, and plated meals are directly comparable. Fall back to
    # macro energy % / per-serving values only when a per-100g nutrient is absent.
    if (p_100 >= 10.0) if p_100 is not None else (p_pct is not None and p_pct >= 20.0):
        presets.append("high-protein")
    if (c_100 <= 10.0) if c_100 is not None else (c_pct is not None and c_pct <= 20.0):
        presets.append("low-carb")
    if (c_100 >= 25.0) if c_100 is not None else (c_pct is not None and c_pct >= 50.0):
        presets.append("high-carb")
    if (f_100 <= 3.0) if f_100 is not None else (f_pct is not None and f_pct <= 25.0):
        presets.append("low-fat")
    if (cal_100 <= 130.0) if cal_100 is not None else (cal_srv is not None and cal_srv <= 400.0):
        presets.append("low-calorie")
    if (fib_100 >= 3.0) if fib_100 is not None else (fiber_per_100kcal is not None and fiber_per_100kcal >= 1.5):
        presets.append("high-fiber")

    has_nutrition = any(v is not None for v in per_serving.values()) or any(
        v is not None for v in per_100g.values()
    )
    return {
        "has_nutrition": has_nutrition,
        "per_serving": per_serving,
        "per_100g": per_100g,
        "macro_pct": macro_pct,
        "fiber_per_100kcal": fiber_per_100kcal,
        "presets": presets,
    }


def matches_nutrition_filters(
    metrics: dict[str, Any] | None,
    *,
    presets: Iterable[str] = (),
    basis: str = DEFAULT_NUTRITION_BASIS,
    min_protein: float | None = None,
    max_protein: float | None = None,
    min_carbs: float | None = None,
    max_carbs: float | None = None,
    min_calories: float | None = None,
    max_calories: float | None = None,
    max_fat: float | None = None,
    min_fiber: float | None = None,
) -> bool:
    """Return True if *metrics* satisfies all requested presets and numeric bounds."""
    m = metrics if isinstance(metrics, dict) else compute_nutrition_metrics(None)
    wanted_presets = [str(p or "").strip().lower() for p in (presets or ()) if str(p or "").strip()]
    if wanted_presets:
        have = {str(p).lower() for p in (m.get("presets") or ())}
        for pk in wanted_presets:
            if pk not in have:
                return False

    bucket_key = "per_serving" if str(basis or DEFAULT_NUTRITION_BASIS).strip().lower() == "serving" else "per_100g"
    vals = m.get(bucket_key) if isinstance(m.get(bucket_key), dict) else {}

    checks = (
        ("protein", min_protein, max_protein),
        ("carbs", min_carbs, max_carbs),
        ("calories", min_calories, max_calories),
        ("fat", None, max_fat),
        ("fiber", min_fiber, None),
    )
    for field, lo, hi in checks:
        if lo is None and hi is None:
            continue
        raw = vals.get(field)
        if raw is None:
            return False
        if lo is not None and raw < lo:
            return False
        if hi is not None and raw > hi:
            return False
    return True


def _first_present(*vals: float | None) -> float | None:
    for v in vals:
        if v is not None:
            return v
    return None


def nutrition_sort_key(metrics: dict[str, Any] | None, sort_mode: str) -> tuple[int, float, float]:
    """Return ``(rank, primary, tiebreak)``; rank 0 = per-100g, 1 = fallback, 2 = missing."""
    m = metrics if isinstance(metrics, dict) else {}
    ps = m.get("per_serving") if isinstance(m.get("per_serving"), dict) else {}
    p100 = m.get("per_100g") if isinstance(m.get("per_100g"), dict) else {}
    mp = m.get("macro_pct") if isinstance(m.get("macro_pct"), dict) else {}
    mode = str(sort_mode or "").strip().lower()

    if mode in ("protein_desc", "protein_asc"):
        sign = -1.0 if mode.endswith("_desc") else 1.0
        if p100.get("protein") is not None:
            return (0, sign * float(p100["protein"]), sign * float(mp.get("protein") or 0.0))
        if mp.get("protein") is not None:
            return (1, sign * float(mp["protein"]), sign * float(ps.get("protein") or 0.0))
        return (2, 0.0, 0.0)
    if mode in ("carbs_asc", "carbs_desc"):
        sign = -1.0 if mode.endswith("_desc") else 1.0
        if p100.get("carbs") is not None:
            return (0, sign * float(p100["carbs"]), sign * float(mp.get("carbs") or 0.0))
        if mp.get("carbs") is not None:
            return (1, sign * float(mp["carbs"]), sign * float(ps.get("carbs") or 0.0))
        return (2, 0.0, 0.0)
    if mode in ("fat_asc", "fat_desc"):
        sign = -1.0 if mode.endswith("_desc") else 1.0
        if p100.get("fat") is not None:
            return (0, sign * float(p100["fat"]), sign * float(mp.get("fat") or 0.0))
        if mp.get("fat") is not None:
            return (1, sign * float(mp["fat"]), sign * float(ps.get("fat") or 0.0))
        return (2, 0.0, 0.0)
    if mode in ("calories_asc", "calories_desc"):
        sign = -1.0 if mode.endswith("_desc") else 1.0
        if p100.get("calories") is not None:
            return (0, sign * float(p100["calories"]), sign * float(ps.get("calories") or 0.0))
        if ps.get("calories") is not None:
            return (1, sign * float(ps["calories"]), 0.0)
        return (2, 0.0, 0.0)
    if mode == "fiber_desc":
        if p100.get("fiber") is not None:
            return (0, -float(p100["fiber"]), -float(ps.get("fiber") or 0.0))
        if m.get("fiber_per_100kcal") is not None:
            return (1, -float(m["fiber_per_100kcal"]), -float(ps.get("fiber") or 0.0))
        if ps.get("fiber") is not None:
            return (1, -float(ps["fiber"]), 0.0)
        return (2, 0.0, 0.0)
    return (0, 0.0, 0.0)


def active_macro_for_state(
    sort_mode: str = "",
    presets: Iterable[str] = (),
    *,
    min_protein: float | None = None,
    max_protein: float | None = None,
    min_carbs: float | None = None,
    max_carbs: float | None = None,
    min_calories: float | None = None,
    max_calories: float | None = None,
    max_fat: float | None = None,
    min_fiber: float | None = None,
) -> set[str]:
    """Return macro identifiers to visually highlight on cards."""
    active: set[str] = set()
    mode = str(sort_mode or "").strip().lower()
    if mode.startswith("protein_"):
        active.add("protein")
    elif mode.startswith("carbs_"):
        active.add("carbs")
    elif mode.startswith("fat_"):
        active.add("fat")
    elif mode.startswith("calories_"):
        active.add("calories")
    elif mode.startswith("fiber_"):
        active.add("fiber")

    for p in presets or ():
        pk = str(p or "").strip().lower()
        macro = _PRESET_TO_MACRO.get(pk)
        if macro:
            active.add(macro)

    if min_protein is not None or max_protein is not None:
        active.add("protein")
    if min_carbs is not None or max_carbs is not None:
        active.add("carbs")
    if min_calories is not None or max_calories is not None:
        active.add("calories")
    if max_fat is not None:
        active.add("fat")
    if min_fiber is not None:
        active.add("fiber")
    return active


__all__ = [
    "DEFAULT_NUTRITION_BASIS",
    "NUTRITION_PRESETS",
    "NUTRITION_PRESET_KEYS",
    "NUTRITION_SORT_MODES",
    "active_macro_for_state",
    "compute_nutrition_metrics",
    "matches_nutrition_filters",
    "nutrition_sort_key",
]
