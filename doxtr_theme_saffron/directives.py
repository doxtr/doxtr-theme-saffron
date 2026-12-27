"""Recipe directives, inline roles, AST nodes, and environment index for Saffron."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from docutils import nodes
from docutils.parsers.rst import Directive, directives
from sphinx.util import logging
from sphinx.util.docutils import SphinxRole

from .allergens import detect_allergens
from .i18n import (
    apply_recipe_translation,
    build_recipe_search_terms,
    collect_translation_file_paths,
    load_all_recipe_translations,
    normalize_lang,
    t as i18n_t,
)
from .nutrition_db import (
    DEFAULT_DB_PATH,
    DEFAULT_NUTRITION_FIELDS,
    NutritionLookupEngine,
    compute_recipe_nutrition_from_ingredients,
)
from .nutrition_filters import compute_nutrition_metrics
from .quantities import (
    ParsedIngredient,
    canonical_unit,
    compute_mixed_nutrition,
    convert_unit,
    format_human_duration,
    format_iso_duration,
    format_number,
    format_quantity,
    parse_duration_minutes,
    parse_duration_seconds,
    parse_ingredients_lines,
    parse_quantity,
    parse_servings,
    parse_temperature,
    parse_weight_grams,
)
from .schema_recipe import (
    SCHEMA_ORG_RECIPE_URL,
    category_match_keys,
    detect_recipe_format,
    load_schema_recipe,
    normalize_recipe_categories,
    saffron_to_schema_jsonld,
    schema_to_saffron_model,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Custom Docutils AST Nodes
# ---------------------------------------------------------------------------
class recipe_card_node(nodes.General, nodes.Element):
    """Top-level recipe container holding hero, meta, ingredients, steps, notes."""


class recipe_hero_node(nodes.General, nodes.Element):
    """Hero wrapper holding optional real ``nodes.image`` so Sphinx copies assets."""


class recipe_gallery_node(nodes.General, nodes.Element):
    """Gallery wrapper holding additional final-product ``nodes.image`` nodes."""


class recipe_ingredients_node(nodes.General, nodes.Element):
    """Structured ingredients group carrying ``ParsedIngredient`` dicts."""


class recipe_steps_node(nodes.General, nodes.Element):
    """Ordered preparation steps container (children are ``recipe_step_node``)."""


class recipe_step_node(nodes.General, nodes.Element):
    """Single numbered recipe step allowing nested RST and inline roles."""


class recipe_equipment_node(nodes.General, nodes.Element):
    """List of kitchen tools/equipment."""


class recipe_nutrition_node(nodes.General, nodes.Element):
    """Nutrition facts table (label, value)."""


class recipe_note_node(nodes.General, nodes.Element):
    """Chef's note, pairing, storage, swap, or make-ahead callout."""


class recipe_index_node(nodes.General, nodes.Element):
    """Filterable food-blog recipe index resolved on ``doctree-resolved``."""


class recipe_qty_node(nodes.Inline, nodes.TextElement):
    """Live-recalculating inline quantity role (``:qty:`250 g```)."""


class recipe_timer_node(nodes.Inline, nodes.TextElement):
    """Interactive kitchen timer pill role (``:timer:`25 min```)."""


class recipe_pdf_spread_node(nodes.General, nodes.Element):
    """Two-column side-by-side cookbook spread wrapper (LaTeX PDF only)."""


class recipe_pdf_col_break_node(nodes.General, nodes.Element):
    """Column switch marker inside ``recipe_pdf_spread_node`` (LaTeX PDF only)."""


class recipe_latex_hook_node(nodes.General, nodes.Element):
    """Raw LaTeX layout hook emitted ahead of recipe sections/chapters."""


ALL_RECIPE_NODES = (
    recipe_card_node,
    recipe_hero_node,
    recipe_gallery_node,
    recipe_ingredients_node,
    recipe_steps_node,
    recipe_step_node,
    recipe_equipment_node,
    recipe_nutrition_node,
    recipe_note_node,
    recipe_index_node,
    recipe_qty_node,
    recipe_timer_node,
    recipe_pdf_spread_node,
    recipe_pdf_col_break_node,
    recipe_latex_hook_node,
)


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")
    return slug or "recipe"


def _split_csv_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [part.strip() for part in str(raw).split(",") if part.strip()]


def _parse_kv_rows(lines: list[str]) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "|" in line:
            k, v = line.split("|", 1)
            rows.append((k.strip(), v.strip()))
        elif ":" in line:
            k, v = line.split(":", 1)
            rows.append((k.strip(), v.strip()))
        else:
            rows.append((line, ""))
    return rows


def _parse_equipment_lines(lines: list[str]) -> list[str]:
    items: list[str] = []
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        line = re.sub(r"^[-*+]\s+", "", line)
        if line:
            items.append(line)
    return items


def _ensure_recipe_store(env: Any) -> dict[str, list[dict[str, Any]]]:
    store = getattr(env, "doxtr_saffron_recipes", None)
    if store is None:
        store = {}
        env.doxtr_saffron_recipes = store
    return store


def _resolve_optional_path(raw: str, srcdir: Path) -> Path | None:
    text = str(raw or "").strip()
    if not text:
        return None
    p = Path(text).expanduser()
    if not p.is_absolute():
        p = srcdir / p
    return p


def _get_nutrition_engine(env: Any) -> NutritionLookupEngine:
    config = env.config
    srcdir = Path(str(getattr(env, "srcdir", ".") or "."))
    db_cfg = str(getattr(config, "doxtr_theme_saffron_nutrition_db", "") or "").strip()
    db_path = _resolve_optional_path(db_cfg, srcdir)
    if db_path is None:
        env_db = os.environ.get("DOXTR_SAFFRON_NUTRITION_DB", "").strip()
        if env_db:
            db_path = Path(env_db).expanduser()
        elif DEFAULT_DB_PATH.is_file():
            db_path = DEFAULT_DB_PATH

    pantry_cfg = str(getattr(config, "doxtr_theme_saffron_pantry", "") or "").strip()
    pantry_path = _resolve_optional_path(pantry_cfg, srcdir)
    if pantry_path is None:
        for candidate_name in ("pantry.json", "pantry.yaml", "pantry.yml"):
            cand = srcdir / candidate_name
            if cand.is_file():
                pantry_path = cand
                break

    if db_path is not None and db_path.is_file():
        env.note_dependency(str(db_path))
    if pantry_path is not None and pantry_path.is_file():
        env.note_dependency(str(pantry_path))

    db_mtime = db_path.stat().st_mtime if (db_path is not None and db_path.is_file()) else None
    p_mtime = pantry_path.stat().st_mtime if (pantry_path is not None and pantry_path.is_file()) else None
    cache_key = (str(db_path or ""), db_mtime, str(pantry_path or ""), p_mtime)
    cached = getattr(env, "_doxtr_saffron_nutrition_cache", None)
    if cached is not None and cached[0] == cache_key:
        return cached[1]

    engine = NutritionLookupEngine(
        db_path=db_path if (db_path is not None and db_path.is_file()) else None,
        pantry_path=pantry_path if (pantry_path is not None and pantry_path.is_file()) else None,
    )
    env._doxtr_saffron_nutrition_cache = (cache_key, engine)
    return engine


def collect_all_recipes(env: Any) -> list[dict[str, Any]]:
    """Return all registered recipes across the Sphinx project in deterministic order."""
    store = _ensure_recipe_store(env)
    items: list[dict[str, Any]] = []
    for docname in sorted(store):
        for rec in store[docname]:
            items.append(dict(rec))
    return items


def _collect_ingredients_from_node(card: recipe_card_node) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    running_idx = 0
    for block in card.findall(recipe_ingredients_node):
        updated_items: list[dict[str, Any]] = []
        for item in block.get("items", []):
            item_copy = dict(item)
            item_copy["index"] = running_idx
            running_idx += 1
            updated_items.append(item_copy)
            out.append(item_copy)
        block["items"] = updated_items
    return out


# ---------------------------------------------------------------------------
# Directives
# ---------------------------------------------------------------------------
_SCHEMA_FILE_EXTS = frozenset(
    {
        ".jsonld",
        ".json",
        ".ttl",
        ".turtle",
        ".rdf",
        ".xml",
        ".nt",
        ".n3",
        ".trig",
        ".nq",
        ".html",
        ".htm",
        ".xhtml",
        ".txt",
    }
)

_STEP_TIMER_PAT = (
    r"\b\d+(?:[.,]\d+)?\s*(?:days?|d|tage?|jours?|giorni|giorno|d[ií]as?|ġurnata|jiem|"
    r"hours?|hrs?|hr|h|stunden?|std\.?|heures?|ore|ora|horas?|siegħa|sigħat|"
    r"minutes?|mins?|min\.?|minuten?|minuti|minuto|minutos?|minuta|"
    r"seconds?|secs?|sec\.?|sekunden?|sek\.?|secondes?|secondi|secondo|segundos?|sekondi|sekonda)"
    r"(?:\s+\d+(?:[.,]\d+)?\s*(?:hours?|hrs?|hr|h|stunden?|std\.?|heures?|ore|ora|horas?|siegħa|sigħat|"
    r"minutes?|mins?|min\.?|minuten?|minuti|minuto|minutos?|minuta|"
    r"seconds?|secs?|sec\.?|sekunden?|sek\.?|secondes?|secondi|secondo|segundos?|sekondi|sekonda))*\b"
)
_STEP_QTY_PAT = (
    r"\b(?:\d+\s+\d+\s*/\s*\d+|\d+\s*/\s*\d+|\d+(?:[.,]\d+)?|[\u00bc-\u00be\u2150-\u215e])"
    r"(?:\s*[-–—]\s*(?:\d+\s*/\s*\d+|\d+(?:[.,]\d+)?))?\s*"
    r"(?:fl\.?\s*oz\.?|kg|mg|g|ml|cl|dl|l|L|tbsp\.?|tsp\.?|cups?|oz|lbs|lb|EL|TL)(?![A-Za-z0-9°%])"
)
_STEP_INLINE_RE = re.compile(
    rf"(?P<timer>{_STEP_TIMER_PAT})|(?P<qty>{_STEP_QTY_PAT})",
    re.IGNORECASE,
)


def build_step_inline_nodes(text: str) -> list[nodes.Node]:
    """Convert plain-text ``HowToStep`` instructions into text + ``:timer:`` + ``:qty:`` nodes."""
    out: list[nodes.Node] = []
    pos = 0
    for m in _STEP_INLINE_RE.finditer(text):
        start, end = m.span()
        if start > pos:
            out.append(nodes.Text(text[pos:start]))
        matched = m.group(0)
        if m.group("timer"):
            secs = parse_duration_seconds(matched)
            if secs and secs > 0:
                tnode = recipe_timer_node(matched, matched)
                tnode["raw"] = matched
                tnode["seconds"] = secs
                tnode["classes"] = ["saffron-timer-pill"]
                out.append(tnode)
            else:
                out.append(nodes.Text(matched))
        else:
            # Skip bare "1 g/..." or percentages/dimensions already excluded
            qty = parse_quantity(matched)
            if qty.scalable and qty.value is not None and qty.dimension in ("mass", "volume"):
                qnode = recipe_qty_node(matched, matched)
                qnode["raw"] = matched
                qnode["value"] = qty.value
                qnode["max_value"] = qty.max_value
                qnode["unit"] = qty.unit
                qnode["dimension"] = qty.dimension
                qnode["decimal_style"] = qty.decimal_style
                qnode["scalable"] = True
                qnode["classes"] = ["saffron-inline-qty"]
                out.append(qnode)
            else:
                out.append(nodes.Text(matched))
        pos = end
    if pos < len(text):
        out.append(nodes.Text(text[pos:]))
    return out


def _resolve_image_for_sphinx(
    env: Any,
    img_arg: str,
    source_file: Path | None = None,
) -> tuple[str, str]:
    """Return ``(docutils_uri, relfn_from_srcdir)`` and register local assets with Sphinx."""
    clean_arg = str(img_arg or "").strip()
    if not clean_arg:
        return "", ""
    if clean_arg.startswith(("http://", "https://", "data:")):
        return clean_arg, ""
    img_uri = clean_arg
    if source_file is not None:
        doc_dir = Path(env.doc2path(env.docname)).parent
        resolved = (source_file.parent / clean_arg).resolve()
        if resolved.is_file():
            img_uri = os.path.relpath(resolved, doc_dir).replace(os.sep, "/")
    relfn, _absfn = env.relfn2path(img_uri)
    env.images.add_file(env.docname, relfn)
    return img_uri, relfn


def populate_card_from_schema(
    env: Any,
    card: recipe_card_node,
    model: dict[str, Any],
    *,
    source_file: Path | None = None,
) -> tuple[list[str], list[dict[str, str]]]:
    """Populate a ``recipe_card_node`` from a normalized Saffron schema model."""
    title_str = str(model.get("title") or "")
    image_arg = str(model.get("image") or "").strip()
    image_rel = ""
    if image_arg:
        img_uri, image_rel = _resolve_image_for_sphinx(env, image_arg, source_file=source_file)
        hero = recipe_hero_node()
        hero["classes"] = ["saffron-recipe-hero-media"]
        img_node = nodes.image(
            uri=img_uri,
            alt=str(model.get("image_alt") or title_str),
            classes=["saffron-recipe-hero-img", "no-auto-image-adapt"],
        )
        hero += img_node
        card += hero
    card["image"] = image_rel

    # Additional final-product gallery images (image[1:])
    extra_entries_meta: list[dict[str, str]] = []
    raw_extras = list(model.get("extra_images") or [])
    if raw_extras:
        gallery = recipe_gallery_node()
        gallery["classes"] = ["saffron-recipe-gallery-wrap"]
        for ex in raw_extras:
            ex_arg = str((ex or {}).get("url") or "").strip()
            if not ex_arg:
                continue
            ex_alt = str(ex.get("alt") or title_str).strip()
            ex_uri, ex_rel = _resolve_image_for_sphinx(env, ex_arg, source_file=source_file)
            item_box = nodes.container(classes=["saffron-gallery-item"])
            item_box += nodes.image(
                uri=ex_uri,
                alt=ex_alt,
                classes=["saffron-gallery-img", "no-auto-image-adapt"],
            )
            if ex_alt and ex_alt != title_str:
                item_box += nodes.paragraph(text=ex_alt, classes=["saffron-gallery-caption"])
            gallery += item_box
            extra_entries_meta.append({"rel": ex_rel, "url": ex_arg, "alt": ex_alt})
        if gallery.children:
            card += gallery
    card["extra_images"] = extra_entries_meta

    ing_items = list(model.get("ingredients") or [])
    if ing_items:
        ing_node = recipe_ingredients_node()
        ing_node["classes"] = ["saffron-ingredients-block"]
        ing_node["group"] = ""
        ing_node["items"] = ing_items
        card += ing_node

    step_strs = list(model.get("steps") or [])
    raw_step_imgs = list(model.get("step_images") or [])
    resolved_step_imgs: list[list[dict[str, str]]] = []
    if step_strs:
        steps_node = recipe_steps_node()
        steps_node["classes"] = ["saffron-steps-block"]
        steps_node["title"] = ""
        for idx, stext in enumerate(step_strs, start=1):
            snode = recipe_step_node()
            snode["number"] = idx
            para = nodes.paragraph()
            for inl in build_step_inline_nodes(stext):
                para += inl
            snode += para
            per_step_meta: list[dict[str, str]] = []
            s_imgs = list(raw_step_imgs[idx - 1]) if (idx - 1) < len(raw_step_imgs) else []
            if s_imgs:
                media_box = nodes.container(classes=["saffron-step-media"])
                for si in s_imgs:
                    si_arg = str((si or {}).get("url") or "").strip()
                    if not si_arg:
                        continue
                    si_alt = str(si.get("alt") or f"Step {idx}").strip()
                    si_uri, si_rel = _resolve_image_for_sphinx(env, si_arg, source_file=source_file)
                    media_box += nodes.image(
                        uri=si_uri,
                        alt=si_alt,
                        classes=["saffron-step-img", "no-auto-image-adapt"],
                    )
                    if si_alt and si_alt != f"Step {idx}":
                        media_box += nodes.paragraph(text=si_alt, classes=["saffron-step-caption"])
                    per_step_meta.append({"rel": si_rel, "url": si_arg, "alt": str(si.get("alt") or "").strip()})
                if media_box.children:
                    snode += media_box
            resolved_step_imgs.append(per_step_meta)
            steps_node += snode
        card += steps_node
    card["step_images"] = resolved_step_imgs

    equip_items = list(model.get("equipment") or [])
    if equip_items:
        enode = recipe_equipment_node()
        enode["classes"] = ["saffron-equipment-block"]
        enode["title"] = "Equipment"
        enode["items"] = equip_items
        card += enode

    nutr_data = model.get("nutrition")
    if isinstance(nutr_data, dict):
        nnode = recipe_nutrition_node()
        nnode["classes"] = ["saffron-nutrition-block"]
        nnode["title"] = str(nutr_data.get("title") or "Nutrition")
        nnode["per"] = str(nutr_data.get("per") or "per serving")
        nnode["rows"] = list(nutr_data.get("rows") or [])
        nnode["components"] = list(nutr_data.get("components") or [])
        nnode["total_weight_raw"] = str(nutr_data.get("total_weight_raw") or "")
        nnode["serving_weight_raw"] = str(nutr_data.get("serving_weight_raw") or "")
        nnode["basis"] = ""
        card += nnode

    note_items = list(model.get("notes") or [])
    for note in note_items:
        nt = str(note.get("note_type") or "tip").lower()
        ntitle = str(note.get("title") or "Kitchen Note")
        ntext = str(note.get("text") or "")
        if not ntext:
            continue
        rnote = recipe_note_node()
        rnote["classes"] = ["saffron-note", f"saffron-note-{_slugify(nt)}"]
        rnote["note_type"] = nt
        rnote["title"] = ntitle
        rnote += nodes.paragraph(text=ntext)
        card += rnote

    return equip_items, note_items


def _build_nutrition_summary(
    primary_profile: dict[str, Any] | None,
    base_schema: dict[str, Any] | None,
    *,
    base_servings: float,
    yield_unit: str,
    fallback_profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build compact per-serving and total nutrient dicts for meal-plan math."""
    keys = (
        "calories",
        "proteinContent",
        "carbohydrateContent",
        "fatContent",
        "fiberContent",
        "sodiumContent",
        "sugarContent",
    )
    per_serving: dict[str, float] = {}
    per_100g: dict[str, float] = {}
    total: dict[str, float] = {}
    total_weight_g: float | None = None
    serving_weight_g: float | None = None
    if isinstance(primary_profile, dict):
        for item in primary_profile.get("nutrients_per_serving") or ():
            if isinstance(item, dict) and item.get("key") in keys:
                try:
                    per_serving[str(item["key"])] = round(float(item["value"]), 2)
                except (TypeError, ValueError):
                    pass
        for item in primary_profile.get("nutrients_per_100g") or ():
            if isinstance(item, dict) and item.get("key") in keys:
                try:
                    per_100g[str(item["key"])] = round(float(item["value"]), 2)
                except (TypeError, ValueError):
                    pass
        for item in primary_profile.get("nutrients_total") or ():
            if isinstance(item, dict) and item.get("key") in keys:
                try:
                    total[str(item["key"])] = round(float(item["value"]), 2)
                except (TypeError, ValueError):
                    pass
        if primary_profile.get("total_weight_g") is not None:
            try:
                total_weight_g = round(float(primary_profile["total_weight_g"]), 2)
            except (TypeError, ValueError):
                pass
        if primary_profile.get("serving_weight_g") is not None:
            try:
                serving_weight_g = round(float(primary_profile["serving_weight_g"]), 2)
            except (TypeError, ValueError):
                pass

    if not per_serving and isinstance(base_schema, dict):
        raw_nutr = base_schema.get("nutrition")
        if isinstance(raw_nutr, dict):
            for k in keys:
                raw_val = raw_nutr.get(k)
                if raw_val is None or raw_val == "":
                    continue
                m = re.search(r"([0-9]+(?:[.,][0-9]+)?)", str(raw_val))
                if m:
                    val = float(m.group(1).replace(",", "."))
                    per_serving[k] = round(val, 2)
                    if base_servings > 0:
                        total[k] = round(val * base_servings, 2)

    if isinstance(fallback_profile, dict):
        fb_scale = 1.0
        manual_cal = per_serving.get("calories")
        fb_cal: float | None = None
        for item in fallback_profile.get("nutrients_per_serving") or ():
            if isinstance(item, dict) and item.get("key") == "calories":
                try:
                    fb_cal = float(item["value"])
                except (TypeError, ValueError):
                    fb_cal = None
                break
        if manual_cal and manual_cal > 0 and fb_cal and fb_cal > 0:
            ratio = manual_cal / fb_cal
            if 0.02 <= ratio <= 20.0 and abs(ratio - 1.0) > 0.25:
                fb_scale = ratio

        for item in fallback_profile.get("nutrients_per_serving") or ():
            if isinstance(item, dict) and item.get("key") in keys:
                k = str(item["key"])
                if k not in per_serving:
                    try:
                        per_serving[k] = round(float(item["value"]) * fb_scale, 2)
                    except (TypeError, ValueError):
                        pass
        for item in fallback_profile.get("nutrients_per_100g") or ():
            if isinstance(item, dict) and item.get("key") in keys:
                k = str(item["key"])
                if k not in per_100g:
                    try:
                        per_100g[k] = round(float(item["value"]), 2)
                    except (TypeError, ValueError):
                        pass
        for item in fallback_profile.get("nutrients_total") or ():
            if isinstance(item, dict) and item.get("key") in keys:
                k = str(item["key"])
                if k not in total:
                    try:
                        total[k] = round(float(item["value"]), 2)
                    except (TypeError, ValueError):
                        pass
        if total_weight_g is None and fallback_profile.get("total_weight_g") is not None:
            try:
                total_weight_g = round(float(fallback_profile["total_weight_g"]), 2)
            except (TypeError, ValueError):
                pass
        if serving_weight_g is None and fallback_profile.get("serving_weight_g") is not None:
            try:
                serving_weight_g = round(float(fallback_profile["serving_weight_g"]), 2)
            except (TypeError, ValueError):
                pass

    if base_servings > 0:
        for k, v in per_serving.items():
            if k not in total:
                total[k] = round(v * base_servings, 2)

    summary: dict[str, Any] = {
        "base_servings": float(base_servings),
        "yield_unit": str(yield_unit or "servings"),
        "has_nutrition": bool(per_serving or per_100g),
        "per_serving": per_serving,
        "per_100g": per_100g,
        "total": total,
    }
    if total_weight_g is not None:
        summary["total_weight_g"] = total_weight_g
    if serving_weight_g is not None:
        summary["serving_weight_g"] = serving_weight_g
    metrics = compute_nutrition_metrics(summary)
    summary["macro_pct"] = metrics["macro_pct"]
    summary["fiber_per_100kcal"] = metrics["fiber_per_100kcal"]
    summary["presets"] = metrics["presets"]
    return summary


def finalize_recipe_card(
    env: Any,
    card: recipe_card_node,
    *,
    schema_format: str,
    base_schema: dict[str, Any] | None = None,
    equipment_override: list[str] | None = None,
    notes_override: list[dict[str, str]] | None = None,
    lineno: int | None = None,
) -> list[nodes.Node]:
    """Finalize nutrition, timers, schema JSON-LD, and environment registry entry for a recipe card."""
    config = env.config
    recipe_id = str(card["recipe_id"])
    title = str(card["title"])
    base_servings = float(card["base_servings"])
    yield_unit = str(card["yield_unit"])
    decimal_sep = str(card["decimal_sep"])

    schema_url = str(getattr(config, "doxtr_theme_saffron_schema_url", SCHEMA_ORG_RECIPE_URL) or SCHEMA_ORG_RECIPE_URL)
    export_jsonld = bool(getattr(config, "doxtr_theme_saffron_export_jsonld", True))
    prefix = "../" * env.docname.count("/")
    jsonld_href = f"{prefix}_static/recipes/{recipe_id}.jsonld"
    card["schema_url"] = schema_url
    card["schema_format"] = schema_format
    card["jsonld_href"] = jsonld_href
    card["export_jsonld"] = export_jsonld
    card["kitchen_connect"] = bool(getattr(config, "doxtr_theme_saffron_kitchen_connect", False))
    card["public_base_url"] = str(getattr(config, "doxtr_theme_saffron_public_base_url", "") or "").strip().rstrip("/")

    all_ingredients = _collect_ingredients_from_node(card)
    nutr_ingredients = list(card.get("canonical_ingredients") or all_ingredients)
    active_lang = normalize_lang(card.get("lang") or getattr(config, "language", None))

    est_weight_g = 0.0
    for ing in nutr_ingredients:
        qty = ing.get("quantity") or {}
        if not ing.get("scalable") or qty.get("value") is None:
            continue
        q_val = float(qty["value"])
        q_unit = str(qty.get("unit") or "")
        q_dim = qty.get("dimension")
        try:
            if q_dim == "mass" and q_unit:
                est_weight_g += convert_unit(q_val, q_unit, "g")
            elif q_dim == "volume" and q_unit:
                est_weight_g += convert_unit(q_val, q_unit, "ml")
        except ValueError:
            pass
    est_weight_opt = est_weight_g if est_weight_g > 0 else None

    inferred_dec = "."
    if decimal_sep == "auto":
        comma_count = sum(
            1 for i in all_ingredients if i.get("quantity", {}).get("decimal_style") == ","
        )
        dot_count = sum(
            1
            for i in all_ingredients
            if i.get("quantity", {}).get("decimal_style") == "."
            and ("." in str(i.get("amount_raw", "")))
        )
        if comma_count > dot_count:
            inferred_dec = ","
    else:
        inferred_dec = decimal_sep
    card["effective_decimal_sep"] = inferred_dec

    timer_idx = 0
    for tnode in card.findall(recipe_timer_node):
        tnode["recipe_id"] = recipe_id
        tnode["recipe_title"] = title
        tnode["pill_index"] = timer_idx
        timer_idx += 1

    step_texts: list[str] = []
    for snode in card.findall(recipe_step_node):
        direct_paras = [ch for ch in snode.children if isinstance(ch, nodes.paragraph)]
        if direct_paras:
            txt = " ".join(" ".join(p.astext().split()) for p in direct_paras).strip()
        else:
            txt = " ".join(snode.astext().split())
        if txt:
            step_texts.append(txt)

    equipment_items = list(equipment_override or [])
    if not equipment_items:
        for enode in card.findall(recipe_equipment_node):
            equipment_items.extend(str(x) for x in enode.get("items") or [] if str(x).strip())

    note_items = list(notes_override or [])
    if not note_items:
        for nnode in card.findall(recipe_note_node):
            ntxt = " ".join(nnode.astext().split())
            if ntxt:
                note_items.append(
                    {
                        "note_type": str(nnode.get("note_type") or "tip"),
                        "title": str(nnode.get("title") or "Kitchen Note"),
                        "text": ntxt,
                    }
                )

    nutrition_rows: list[tuple[str, str]] = []
    primary_nutrition_profile: dict[str, Any] | None = None
    auto_profile: dict[str, Any] | None = None
    nutr_nodes = list(card.findall(recipe_nutrition_node))
    effective_nutr_mode = str(
        card.get("nutrition_mode")
        or getattr(config, "doxtr_theme_saffron_nutrition_mode", "auto")
        or "auto"
    ).strip().lower()
    nutr_fields = list(
        getattr(config, "doxtr_theme_saffron_nutrition_fields", DEFAULT_NUTRITION_FIELDS)
        or DEFAULT_NUTRITION_FIELDS
    )
    warn_unmatched = bool(getattr(config, "doxtr_theme_saffron_nutrition_warn_unmatched", True))
    cooked_weight_g = parse_weight_grams(card.get("cooked_weight"))

    # Compute manual nutrition profile(s) first if present
    for nnode in nutr_nodes:
        explicit_total_g = parse_weight_grams(nnode.get("total_weight_raw")) or cooked_weight_g
        explicit_serv_g = parse_weight_grams(nnode.get("serving_weight_raw"))
        effective_per = str(nnode.get("basis") or nnode.get("per") or "per serving")
        profile = compute_mixed_nutrition(
            list(nnode.get("rows") or []),
            components=list(nnode.get("components") or []) or None,
            per=effective_per,
            base_servings=base_servings,
            yield_unit=yield_unit,
            total_weight_g=explicit_total_g,
            serving_weight_g=explicit_serv_g,
            estimated_weight_g=est_weight_opt,
            decimal_sep=inferred_dec,
        )
        nnode["nutrition_profile"] = profile
        nnode["effective_decimal_sep"] = inferred_dec
        nnode["recipe_id"] = recipe_id
        nnode["recipe_title"] = title

    # Hybrid Option C: automatic ingredient-based calculation + breakdown attachment
    if effective_nutr_mode != "off" and all_ingredients:
        force_auto = (effective_nutr_mode == "ingredients") or any(
            bool(n.get("auto_from_ingredients")) for n in nutr_nodes
        )
        need_auto_engine = (effective_nutr_mode in ("auto", "ingredients")) or force_auto
        if need_auto_engine:
            first_nnode = nutr_nodes[0] if nutr_nodes else None
            auto_total_g = (
                (parse_weight_grams(first_nnode.get("total_weight_raw")) if first_nnode is not None else None)
                or cooked_weight_g
            )
            auto_serv_g = (
                parse_weight_grams(first_nnode.get("serving_weight_raw"))
                if first_nnode is not None
                else None
            )
            engine = _get_nutrition_engine(env)
            auto_profile = compute_recipe_nutrition_from_ingredients(
                nutr_ingredients,
                base_servings=base_servings,
                yield_unit=yield_unit,
                engine=engine,
                total_weight_g=auto_total_g,
                serving_weight_g=auto_serv_g,
                decimal_sep=inferred_dec,
                nutrient_fields=nutr_fields,
            )
            has_auto_values = bool(auto_profile.get("nutrients_per_100g") or auto_profile.get("nutrients_per_serving"))
            if not nutr_nodes and effective_nutr_mode in ("auto", "ingredients") and has_auto_values:
                synth = recipe_nutrition_node()
                synth["classes"] = ["saffron-nutrition-block"]
                synth["title"] = "Nutrition"
                synth["per"] = auto_profile["per"]
                synth_rows = [
                    (str(it["label"]), str(it["formatted"]))
                    for it in (auto_profile["nutrients_per_serving"] or auto_profile["nutrients_per_100g"])
                ]
                synth["rows"] = synth_rows
                synth["components"] = []
                synth["total_weight_raw"] = ""
                synth["serving_weight_raw"] = ""
                synth["basis"] = ""
                synth["auto_from_ingredients"] = True
                synth["nutrition_profile"] = auto_profile
                synth["effective_decimal_sep"] = inferred_dec
                synth["recipe_id"] = recipe_id
                synth["recipe_title"] = title
                card += synth
                nutr_nodes = [synth]
                if warn_unmatched and auto_profile["coverage"]["unmatched_names"]:
                    logger.warning(
                        "saffron nutrition: unmatched ingredients in '%s' (%s): %s",
                        title,
                        recipe_id,
                        ", ".join(auto_profile["coverage"]["unmatched_names"]),
                        location=(env.docname, lineno),
                    )
            elif nutr_nodes and force_auto and has_auto_values:
                target_node = nutr_nodes[0]
                target_node["per"] = auto_profile["per"]
                target_node["rows"] = [
                    (str(it["label"]), str(it["formatted"]))
                    for it in (auto_profile["nutrients_per_serving"] or auto_profile["nutrients_per_100g"])
                ]
                target_node["components"] = []
                target_node["nutrition_profile"] = auto_profile
                target_node["effective_decimal_sep"] = inferred_dec
                target_node["recipe_id"] = recipe_id
                target_node["recipe_title"] = title
                if warn_unmatched and auto_profile["coverage"]["unmatched_names"]:
                    logger.warning(
                        "saffron nutrition: unmatched ingredients in '%s' (%s): %s",
                        title,
                        recipe_id,
                        ", ".join(auto_profile["coverage"]["unmatched_names"]),
                        location=(env.docname, lineno),
                    )
            elif nutr_nodes and effective_nutr_mode == "auto":
                # Preserve manual nutrition values while exposing inspectable breakdown
                manual_prof = dict(nutr_nodes[0].get("nutrition_profile") or {})
                manual_prof["ingredient_breakdown"] = auto_profile["ingredient_breakdown"]
                manual_prof["coverage"] = auto_profile["coverage"]
                manual_prof["auto_nutrition_source"] = auto_profile["nutrition_source"]
                nutr_nodes[0]["nutrition_profile"] = manual_prof

    for nnode in nutr_nodes:
        prof = nnode.get("nutrition_profile")
        if primary_nutrition_profile is None and isinstance(prof, dict):
            primary_nutrition_profile = prof
        nutrition_rows.extend(nnode.get("rows", []))

    store = _ensure_recipe_store(env)
    entries = store.setdefault(env.docname, [])
    detected_allergens = detect_allergens(nutr_ingredients)
    if nutr_ingredients is not all_ingredients:
        for a in detect_allergens(all_ingredients):
            if a not in detected_allergens:
                detected_allergens.append(a)
    nutrition_summary = _build_nutrition_summary(
        primary_nutrition_profile,
        base_schema,
        base_servings=base_servings,
        yield_unit=yield_unit,
        fallback_profile=auto_profile,
    )
    translations_map = dict(card.get("translations") or {})
    alternate_names = list(card.get("alternate_names") or [])
    localized_names = dict(card.get("localized_names") or {})
    localized_name = str(card.get("localized_name") or "")
    in_language = str(card.get("in_language") or "")
    search_terms = list(card.get("search_terms") or [])
    rec_courses = normalize_recipe_categories(card.get("courses") or card.get("course"))
    rec_course_keys = [
        str(k).strip().lower()
        for k in (card.get("course_keys") or rec_courses)
        if str(k).strip()
    ]
    rec_cat_keys = [
        str(k).strip().lower()
        for k in (card.get("category_keys") or category_match_keys(rec_course_keys or rec_courses))
        if str(k).strip()
    ]
    if not search_terms:
        search_terms = build_recipe_search_terms(
            title=title,
            alternate_names=alternate_names,
            localized_names=localized_names,
            tags=list(card["tags"]),
            ingredients=nutr_ingredients,
            cuisine=str(card["cuisine"] or ""),
            course=str(card["course"] or ""),
            courses=rec_courses,
            translations=translations_map,
        )
    record: dict[str, Any] = {
        "id": recipe_id,
        "docname": env.docname,
        "title": title,
        "in_language": in_language,
        "lang": active_lang,
        "localized_name": localized_name,
        "localized_names": localized_names,
        "alternate_names": alternate_names,
        "search_terms": search_terms,
        "translations": translations_map,
        "has_translation": bool(card.get("has_translation")),
        "course_key": rec_course_keys[0] if rec_course_keys else str(card.get("course_key") or card["course"] or "").strip().lower(),
        "course_keys": rec_course_keys,
        "category_keys": rec_cat_keys,
        "difficulty_key": str(card.get("difficulty_key") or card["difficulty"] or "").strip().lower(),
        "season_key": str(card.get("season_key") or card["season"] or "").strip().lower(),
        "subtitle": card["subtitle"],
        "summary": card["summary"],
        "base_servings": base_servings,
        "servings_raw": card["servings_raw"],
        "yield_unit": yield_unit,
        "prep_raw": card["prep_raw"],
        "cook_raw": card["cook_raw"],
        "rest_raw": card["rest_raw"],
        "total_raw": card["total_raw"],
        "prep_min": card["prep_min"],
        "cook_min": card["cook_min"],
        "rest_min": card["rest_min"],
        "total_min": card["total_min"],
        "difficulty": card["difficulty"],
        "course": rec_courses[0] if rec_courses else str(card["course"] or ""),
        "courses": rec_courses,
        "cuisine": card["cuisine"],
        "diets": list(card["diets"]),
        "allergens": detected_allergens,
        "tags": list(card["tags"]),
        "season": card["season"],
        "temp": card["temp"],
        "image": card["image"],
        "image_alt": card["image_alt"],
        "extra_images": list(card.get("extra_images") or []),
        "step_images": list(card.get("step_images") or []),
        "author": card["author"],
        "source": card["source"],
        "date": card["date"],
        "rating": card["rating"],
        "ingredients": [
            {
                "name": ing["name"],
                "amount_raw": ing["amount_raw"],
                "note": ing.get("note", ""),
                "group": ing["group"],
            }
            for ing in all_ingredients
        ],
        "ingredient_names": [ing["name"] for ing in all_ingredients if ing["name"]],
        "steps_count": len(step_texts),
        "steps_plain": step_texts,
        "equipment": equipment_items,
        "notes": note_items,
        "nutrition": [{"label": k, "value": v} for k, v in nutrition_rows],
        "nutrition_profile": primary_nutrition_profile,
        "nutrition_summary": nutrition_summary,
        "estimated_weight_g": round(est_weight_opt, 2) if est_weight_opt else None,
        "iso_prep": format_iso_duration(card["prep_min"]),
        "iso_cook": format_iso_duration(card["cook_min"]),
        "iso_total": format_iso_duration(card["total_min"]),
        "schema_format": schema_format,
        "schema_url": schema_url,
        "jsonld_href": jsonld_href,
    }
    schema_record = record
    if card.get("has_translation") and isinstance(card.get("canonical_model"), dict):
        canon_model = card["canonical_model"]
        canon_ings = [
            {
                "name": str(ing.get("name") or ""),
                "amount_raw": str(ing.get("amount_raw") or ""),
                "note": str(ing.get("note") or ""),
                "group": str(ing.get("group") or ""),
            }
            for ing in (card.get("canonical_ingredients") or canon_model.get("ingredients") or [])
            if isinstance(ing, dict)
        ]
        canon_courses = normalize_recipe_categories(canon_model.get("courses") or canon_model.get("course"))
        canon_eq = [
            str(eq.get("name") or "").strip() if isinstance(eq, dict) else str(eq or "").strip()
            for eq in (canon_model.get("equipment") or [])
        ]
        canon_eq = [e for e in canon_eq if e]
        schema_record = dict(record)
        schema_record.update(
            {
                "title": str(canon_model.get("title") or record.get("title") or ""),
                "subtitle": str(canon_model.get("subtitle") or ""),
                "summary": str(canon_model.get("summary") or ""),
                "servings_raw": str(canon_model.get("servings_raw") or record.get("servings_raw") or ""),
                "courses": canon_courses,
                "course": canon_courses[0] if canon_courses else str(canon_model.get("course") or ""),
                "cuisine": str(canon_model.get("cuisine") or ""),
                "difficulty": str(canon_model.get("difficulty") or ""),
                "season": str(canon_model.get("season") or ""),
                "tags": list(canon_model.get("tags") or []),
                "image_alt": str(canon_model.get("image_alt") or ""),
                "ingredients": canon_ings,
                "steps_plain": [str(s) for s in (canon_model.get("steps") or []) if str(s or "").strip()],
                "equipment": canon_eq,
                "notes": list(canon_model.get("notes") or []),
            }
        )
    record["schema_jsonld"] = saffron_to_schema_jsonld(
        schema_record,
        base_schema=base_schema,
        image_url=(
            base_schema.get("image")
            if isinstance(base_schema, dict)
            and isinstance(base_schema.get("image"), str)
            and base_schema["image"].startswith(("http://", "https://"))
            else (f"../../_images/{Path(card['image']).name}" if card["image"] else None)
        ),
        extra_image_urls=[
            {
                "url": f"../../_images/{Path(ex['rel']).name}" if ex.get("rel") else str(ex.get("url") or ""),
                "alt": str(ex.get("alt") or ""),
            }
            for ex in (record.get("extra_images") or [])
        ]
        if record.get("extra_images")
        else None,
        step_image_urls=[
            [
                {
                    "url": f"../../_images/{Path(si['rel']).name}" if si.get("rel") else str(si.get("url") or ""),
                    "alt": str(si.get("alt") or ""),
                }
                for si in s_list
            ]
            for s_list in (record.get("step_images") or [])
        ]
        if any(record.get("step_images") or [])
        else None,
    )
    if isinstance(base_schema, dict) and base_schema.get("recipeCategory"):
        canon_cats = normalize_recipe_categories(base_schema.get("recipeCategory"))
        if len(canon_cats) == 1:
            record["schema_jsonld"]["recipeCategory"] = canon_cats[0]
        elif len(canon_cats) > 1:
            record["schema_jsonld"]["recipeCategory"] = canon_cats
    entries[:] = [e for e in entries if e.get("id") != recipe_id]
    entries.append(record)
    card["allergens"] = detected_allergens
    card["recipe_record"] = record
    return [card]


def build_recipe_card_from_schema(
    env: Any,
    schema_dict: dict[str, Any],
    *,
    detected_fmt: str,
    source_file: Path | None = None,
    overrides: dict[str, Any] | None = None,
    extra_classes: tuple[str, ...] | list[str] = (),
    lineno: int | None = None,
) -> tuple[recipe_card_node, dict[str, Any]]:
    """Build, populate, and finalize a ``recipe_card_node`` from a schema.org/Recipe dict."""
    config = env.config
    unit_system = str(getattr(config, "doxtr_theme_saffron_unit_system", "original") or "original")
    decimal_sep = str(getattr(config, "doxtr_theme_saffron_decimal_separator", "auto") or "auto")
    smart_units = bool(getattr(config, "doxtr_theme_saffron_smart_units", True))

    model = schema_to_saffron_model(
        schema_dict,
        overrides=overrides or {},
        default_author=str(getattr(config, "author", "") or ""),
    )
    canonical_ingredients = [dict(i) for i in (model.get("ingredients") or [])]
    active_lang = normalize_lang(getattr(config, "language", None))
    srcdir = Path(str(getattr(env, "srcdir", ".") or "."))
    trans_dir_cfg = str(getattr(config, "doxtr_theme_saffron_translations_dir", "locales") or "locales").strip()
    trans_root = srcdir / trans_dir_cfg if trans_dir_cfg else None
    if trans_root is not None:
        for tpath in collect_translation_file_paths(model["id"], trans_root):
            env.note_dependency(str(tpath))
    disk_translations = load_all_recipe_translations(model["id"], trans_root)
    translations_map: dict[str, dict[str, Any]] = dict(model.get("translations") or {})
    translations_map.update(disk_translations)

    localized_names: dict[str, str] = dict(model.get("localized_names") or {})
    alternate_names: list[str] = list(model.get("alternate_names") or [])
    for lcode, tr in translations_map.items():
        ln = str(tr.get("localizedName") or tr.get("name") or "").strip()
        if ln:
            localized_names[lcode] = ln
            if ln != model["title"] and ln not in alternate_names:
                alternate_names.append(ln)
    # Apply sidecar overlay for active build language while keeping canonical title & nutrition intact
    active_trans = translations_map.get(active_lang)
    display_model = apply_recipe_translation(model, active_trans, active_lang)
    display_model["in_language"] = str(model.get("in_language") or "en")
    display_model["alternate_names"] = alternate_names
    display_model["localized_names"] = localized_names
    display_model["translations"] = translations_map
    combined_tags = list(display_model.get("tags") or [])
    for tt in display_model.get("translated_tags") or []:
        if tt not in combined_tags:
            combined_tags.append(tt)
    display_model["search_terms"] = build_recipe_search_terms(
        title=str(model.get("title") or ""),
        alternate_names=alternate_names,
        localized_names=localized_names,
        tags=combined_tags,
        ingredients=canonical_ingredients,
        cuisine=str(model.get("cuisine") or ""),
        course=str(model.get("course") or ""),
        courses=list(model.get("courses") or []),
        translations=translations_map,
    )

    card = recipe_card_node()
    card["ids"] = [display_model["id"]]
    card["classes"] = ["saffron-recipe", *extra_classes]
    for key in (
        "title",
        "localized_name",
        "localized_names",
        "alternate_names",
        "search_terms",
        "translations",
        "in_language",
        "lang",
        "has_translation",
        "course_key",
        "course_keys",
        "category_keys",
        "difficulty_key",
        "season_key",
        "subtitle",
        "summary",
        "base_servings",
        "servings_raw",
        "yield_unit",
        "prep_raw",
        "cook_raw",
        "rest_raw",
        "total_raw",
        "prep_min",
        "cook_min",
        "rest_min",
        "total_min",
        "difficulty",
        "course",
        "courses",
        "cuisine",
        "diets",
        "tags",
        "season",
        "temp",
        "author",
        "source",
        "date",
        "rating",
        "image_alt",
    ):
        card[key] = display_model.get(key)
    card["canonical_ingredients"] = canonical_ingredients
    card["canonical_model"] = model
    card["recipe_id"] = display_model["id"]
    card["nutrition_mode"] = str(display_model.get("nutrition_mode") or "")
    card["cooked_weight"] = str(display_model.get("cooked_weight") or "")
    card["unit_system"] = unit_system
    card["decimal_sep"] = decimal_sep
    card["smart_units"] = smart_units
    card["docname"] = env.docname

    equip_items, note_items = populate_card_from_schema(
        env, card, display_model, source_file=source_file
    )
    finalize_recipe_card(
        env,
        card,
        schema_format=detected_fmt,
        base_schema=schema_dict,
        equipment_override=equip_items,
        notes_override=note_items,
        lineno=lineno,
    )
    return card, display_model


class RecipeDirective(Directive):
    """Primary ``.. recipe::`` directive backed by ``https://schema.org/Recipe``.

    Accepts:
    - External file via ``:file: dish.jsonld`` (or positional file argument)
    - Inline JSON-LD, Microdata, RDFa, Turtle, RDF/XML, N-Triples, N3, TriG, or plain HTML/text
    - Classic RST child directives (``.. ingredients::``, ``.. steps::``, etc.)
    """

    required_arguments = 0
    optional_arguments = 1
    final_argument_whitespace = True
    has_content = True
    option_spec = {
        "file": directives.unchanged,
        "format": directives.unchanged,
        "id": directives.unchanged,
        "subtitle": directives.unchanged,
        "summary": directives.unchanged,
        "servings": directives.unchanged,
        "yield": directives.unchanged,
        "prep": directives.unchanged,
        "cook": directives.unchanged,
        "rest": directives.unchanged,
        "total": directives.unchanged,
        "difficulty": directives.unchanged,
        "course": directives.unchanged,
        "category": directives.unchanged,
        "cuisine": directives.unchanged,
        "diet": directives.unchanged,
        "tags": directives.unchanged,
        "season": directives.unchanged,
        "temp": directives.unchanged,
        "oven": directives.unchanged,
        "image": directives.unchanged,
        "image-alt": directives.unchanged,
        "author": directives.unchanged,
        "source": directives.unchanged,
        "date": directives.unchanged,
        "rating": directives.unchanged,
        "nutrition": directives.unchanged,
        "class": directives.class_option,
    }

    def _resolve_source_file(self, env: Any) -> tuple[Path, str] | None:
        explicit_file = (self.options.get("file") or "").strip()
        candidate = explicit_file
        if not candidate and self.arguments and not self.content:
            arg = self.arguments[0].strip()
            if Path(arg).suffix.lower() in _SCHEMA_FILE_EXTS:
                candidate = arg
        elif not candidate and self.arguments:
            arg = self.arguments[0].strip()
            if Path(arg).suffix.lower() in _SCHEMA_FILE_EXTS:
                candidate = arg
        if not candidate:
            return None
        _relfn, absfn = env.relfn2path(candidate)
        abs_path = Path(absfn)
        if not abs_path.is_file():
            raise self.error(f"Recipe file not found: {candidate} ({abs_path})")
        env.note_dependency(str(abs_path))
        return abs_path, candidate

    def _populate_card_from_schema(
        self,
        env: Any,
        card: recipe_card_node,
        model: dict[str, Any],
        *,
        source_file: Path | None = None,
    ) -> tuple[list[str], list[dict[str, str]]]:
        return populate_card_from_schema(env, card, model, source_file=source_file)

    def _finalize_card(
        self,
        env: Any,
        card: recipe_card_node,
        *,
        schema_format: str,
        base_schema: dict[str, Any] | None = None,
        equipment_override: list[str] | None = None,
        notes_override: list[dict[str, str]] | None = None,
    ) -> list[nodes.Node]:
        return finalize_recipe_card(
            env,
            card,
            schema_format=schema_format,
            base_schema=base_schema,
            equipment_override=equipment_override,
            notes_override=notes_override,
            lineno=getattr(self, "lineno", None),
        )

    def run(self) -> list[nodes.Node]:
        env = self.state.document.settings.env
        config = env.config
        unit_system = str(getattr(config, "doxtr_theme_saffron_unit_system", "original") or "original")
        decimal_sep = str(getattr(config, "doxtr_theme_saffron_decimal_separator", "auto") or "auto")
        smart_units = bool(getattr(config, "doxtr_theme_saffron_smart_units", True))
        default_fmt = str(getattr(config, "doxtr_theme_saffron_default_format", "auto") or "auto")
        explicit_fmt = (self.options.get("format") or "").strip().lower()
        effective_fmt = explicit_fmt or (default_fmt if default_fmt != "auto" else "")

        # Mode 1: External schema.org file (:file: or positional file path)
        file_info = self._resolve_source_file(env)
        inline_text = "\n".join(self.content).strip()
        has_rst_directives = bool(
            re.search(
                r"^\s*\.\.\s+(?:ingredients|steps|equipment|nutrition|recipe-note)::",
                inline_text,
                re.MULTILINE,
            )
        )

        # Mode 2: Inline schema.org content (JSON-LD / Microdata / RDFa / RDF / plain)
        use_inline_schema = False
        if file_info is None and inline_text and not has_rst_directives:
            if explicit_fmt and explicit_fmt not in ("rst", "auto"):
                use_inline_schema = True
            else:
                sniffed = detect_recipe_format(inline_text)
                if sniffed != "none" or inline_text.startswith(("{", "[", "<")):
                    use_inline_schema = True

        if file_info is not None or use_inline_schema:
            source_file: Path | None = None
            if file_info is not None:
                source_file, _orig = file_info
                raw_text = source_file.read_text(encoding="utf-8")
                fmt_hint = explicit_fmt or (None if source_file.suffix.lower() in _SCHEMA_FILE_EXTS else effective_fmt or None)
                schema_dict, detected_fmt = load_schema_recipe(raw_text, fmt=fmt_hint, filename=str(source_file))
            else:
                raw_text = inline_text
                schema_dict, detected_fmt = load_schema_recipe(raw_text, fmt=explicit_fmt or None)

            overrides: dict[str, Any] = dict(self.options)
            if self.arguments and file_info is None:
                overrides.setdefault("title", self.arguments[0].strip())
            elif self.arguments and file_info is not None:
                arg_t = self.arguments[0].strip()
                if Path(arg_t).suffix.lower() not in _SCHEMA_FILE_EXTS:
                    overrides.setdefault("title", arg_t)

            card, _model = build_recipe_card_from_schema(
                env,
                schema_dict,
                detected_fmt=detected_fmt,
                source_file=source_file,
                overrides=overrides,
                extra_classes=list(self.options.get("class", [])),
                lineno=getattr(self, "lineno", None),
            )
            return [card]

        # Mode 3: Classic RST child-directive syntax (100% backwards-compatible)
        if not self.arguments:
            raise self.error(".. recipe:: requires a recipe title, :file:, or schema.org markup content.")
        title = self.arguments[0].strip()
        recipe_id = (self.options.get("id") or _slugify(title)).strip()

        raw_servings = self.options.get("servings") or self.options.get("yield") or "4 servings"
        base_servings, yield_unit = parse_servings(raw_servings)

        prep_raw = (self.options.get("prep") or "").strip()
        cook_raw = (self.options.get("cook") or "").strip()
        rest_raw = (self.options.get("rest") or "").strip()
        total_raw = (self.options.get("total") or "").strip()

        prep_min = parse_duration_minutes(prep_raw)
        cook_min = parse_duration_minutes(cook_raw)
        rest_min = parse_duration_minutes(rest_raw)
        total_min = parse_duration_minutes(total_raw)
        if total_min is None:
            parts_min = [m for m in (prep_min, cook_min, rest_min) if m is not None]
            if parts_min:
                total_min = sum(parts_min)
                total_raw = format_human_duration(total_min)

        temp_info = parse_temperature(self.options.get("temp") or self.options.get("oven"))
        courses = normalize_recipe_categories(self.options.get("course") or self.options.get("category"))
        course = courses[0] if courses else ""
        diets = _split_csv_list(self.options.get("diet"))
        tags = _split_csv_list(self.options.get("tags"))
        cuisine = (self.options.get("cuisine") or "").strip()
        season = (self.options.get("season") or "").strip()
        difficulty = (self.options.get("difficulty") or "").strip()
        author = (self.options.get("author") or getattr(config, "author", "") or "").strip()
        source = (self.options.get("source") or "").strip()
        date_str = (self.options.get("date") or "").strip()
        subtitle = (self.options.get("subtitle") or "").strip()
        summary = (self.options.get("summary") or "").strip()

        rating_val: float | None = None
        if self.options.get("rating"):
            try:
                rating_val = max(0.0, min(5.0, float(self.options["rating"].replace(",", "."))))
            except ValueError:
                rating_val = None

        card = recipe_card_node()
        card["ids"] = [recipe_id]
        card["classes"] = ["saffron-recipe", *self.options.get("class", [])]
        card["recipe_id"] = recipe_id
        card["title"] = title
        card["subtitle"] = subtitle
        card["summary"] = summary
        card["base_servings"] = base_servings
        card["servings_raw"] = raw_servings
        card["yield_unit"] = yield_unit
        card["prep_raw"] = prep_raw
        card["cook_raw"] = cook_raw
        card["rest_raw"] = rest_raw
        card["total_raw"] = total_raw
        card["prep_min"] = prep_min
        card["cook_min"] = cook_min
        card["rest_min"] = rest_min
        card["total_min"] = total_min
        card["difficulty"] = difficulty
        card["course"] = course
        card["courses"] = courses
        card["course_keys"] = [c.lower() for c in courses]
        card["course_key"] = courses[0].lower() if courses else ""
        card["category_keys"] = category_match_keys(courses)
        card["cuisine"] = cuisine
        card["diets"] = diets
        card["tags"] = tags
        card["season"] = season
        card["temp"] = temp_info
        card["author"] = author
        card["source"] = source
        card["date"] = date_str
        card["rating"] = rating_val
        card["nutrition_mode"] = (self.options.get("nutrition") or "").strip().lower()
        card["cooked_weight"] = ""
        card["unit_system"] = unit_system
        card["decimal_sep"] = decimal_sep
        card["smart_units"] = smart_units
        card["docname"] = env.docname

        image_arg = (self.options.get("image") or "").strip()
        image_rel = ""
        if image_arg:
            relfn, _absfn = env.relfn2path(image_arg)
            image_rel = relfn
            hero = recipe_hero_node()
            hero["classes"] = ["saffron-recipe-hero-media"]
            img_alt = (self.options.get("image-alt") or title).strip()
            img_node = nodes.image(
                uri=image_arg,
                alt=img_alt,
                classes=["saffron-recipe-hero-img", "no-auto-image-adapt"],
            )
            env.images.add_file(env.docname, relfn)
            hero += img_node
            card += hero
        card["image"] = image_rel
        card["image_alt"] = (self.options.get("image-alt") or title).strip()

        if self.content:
            inner = nodes.container()
            self.state.nested_parse(self.content, self.content_offset, inner)
            for child in list(inner.children):
                card += child

        return self._finalize_card(env, card, schema_format="none")


class IngredientsDirective(Directive):
    """Structured ``.. ingredients::`` block with pipe or natural line parsing."""

    optional_arguments = 0
    has_content = True
    option_spec = {
        "title": directives.unchanged,
        "group": directives.unchanged,
        "class": directives.class_option,
    }

    def run(self) -> list[nodes.Node]:
        self.assert_has_content()
        group = self.options.get("title") or self.options.get("group") or ""
        parsed = parse_ingredients_lines(list(self.content), default_group=group)
        node = recipe_ingredients_node()
        node["classes"] = ["saffron-ingredients-block", *self.options.get("class", [])]
        node["group"] = group
        node["items"] = [p.to_dict() for p in parsed]
        return [node]


class StepsDirective(Directive):
    """Ordered ``.. steps::`` block supporting nested RST, ``:qty:``, and ``:timer:``."""

    optional_arguments = 0
    has_content = True
    option_spec = {
        "title": directives.unchanged,
        "group": directives.unchanged,
        "class": directives.class_option,
    }

    def run(self) -> list[nodes.Node]:
        self.assert_has_content()
        title = self.options.get("title") or self.options.get("group") or ""
        wrapper = nodes.container()
        self.state.nested_parse(self.content, self.content_offset, wrapper)

        steps_node = recipe_steps_node()
        steps_node["classes"] = ["saffron-steps-block", *self.options.get("class", [])]
        steps_node["title"] = title

        step_idx = 1
        for child in list(wrapper.children):
            if isinstance(child, (nodes.enumerated_list, nodes.bullet_list)):
                for li in child.findall(nodes.list_item, include_self=False):
                    if li.parent is not child:
                        continue
                    snode = recipe_step_node()
                    snode["number"] = step_idx
                    step_idx += 1
                    for item_child in list(li.children):
                        snode += item_child
                    steps_node += snode
            else:
                snode = recipe_step_node()
                snode["number"] = step_idx
                step_idx += 1
                snode += child
                steps_node += snode

        return [steps_node]


class EquipmentDirective(Directive):
    """List of kitchen tools/equipment (``.. equipment::``)."""

    optional_arguments = 0
    has_content = True
    option_spec = {
        "title": directives.unchanged,
        "class": directives.class_option,
    }

    def run(self) -> list[nodes.Node]:
        self.assert_has_content()
        title = self.options.get("title") or "Equipment"
        node = recipe_equipment_node()
        node["classes"] = ["saffron-equipment-block", *self.options.get("class", [])]
        node["title"] = title
        node["items"] = _parse_equipment_lines(list(self.content))
        return [node]


class NutritionDirective(Directive):
    """Nutrition facts table (``.. nutrition::``) with optional mixed-dish components.

    Supports both simple rows (``Calories | 495 kcal``) with optional ``:serving-weight:`` /
    ``:total-weight:`` AND weighted multi-component blocks::

       .. nutrition::
          [Cooked Spaghetti | 500 g]
          Calories | 790 kcal
          Protein | 29 g

          [Bolognese Sauce | 375 g]
          Calories | 540 kcal
          Protein | 36 g
    """

    has_content = True
    option_spec = {
        "title": directives.unchanged,
        "per": directives.unchanged,
        "total-weight": directives.unchanged,
        "yield-weight": directives.unchanged,
        "serving-weight": directives.unchanged,
        "basis": directives.unchanged,
        "auto": directives.flag,
        "from-ingredients": directives.flag,
        "class": directives.class_option,
    }

    def run(self) -> list[nodes.Node]:
        auto_flag = ("auto" in self.options) or ("from-ingredients" in self.options)
        if not auto_flag:
            self.assert_has_content()
        components: list[dict[str, Any]] = []
        flat_rows: list[tuple[str, str]] = []
        current_comp: dict[str, Any] | None = None

        for raw in self.content:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            hdr = re.match(r"^\[\s*(.+?)\s*\]$", line)
            if hdr:
                parts = [p.strip() for p in hdr.group(1).split("|")]
                c_name = parts[0]
                c_weight_raw = parts[1] if len(parts) >= 2 else ""
                c_basis = parts[2] if len(parts) >= 3 else "total"
                current_comp = {
                    "name": c_name,
                    "weight_raw": c_weight_raw,
                    "weight_g": parse_weight_grams(c_weight_raw),
                    "basis": c_basis,
                    "rows": [],
                }
                components.append(current_comp)
                continue
            row_items = _parse_kv_rows([line])
            if not row_items:
                continue
            flat_rows.extend(row_items)
            if current_comp is not None:
                current_comp["rows"].extend(row_items)

        total_weight_raw = (self.options.get("total-weight") or self.options.get("yield-weight") or "").strip()
        serving_weight_raw = (self.options.get("serving-weight") or "").strip()
        basis = (self.options.get("basis") or "").strip()

        node = recipe_nutrition_node()
        node["classes"] = ["saffron-nutrition-block", *self.options.get("class", [])]
        node["title"] = self.options.get("title") or "Nutrition"
        node["per"] = self.options.get("per") or ("mixed batch" if components else "per serving")
        node["rows"] = flat_rows
        node["components"] = components
        node["total_weight_raw"] = total_weight_raw
        node["serving_weight_raw"] = serving_weight_raw
        node["basis"] = basis
        node["auto_from_ingredients"] = auto_flag
        return [node]


class RecipeNoteDirective(Directive):
    """Chef's note callout (``.. recipe-note::``)."""

    optional_arguments = 1
    final_argument_whitespace = True
    has_content = True
    option_spec = {
        "title": directives.unchanged,
        "type": directives.unchanged,
        "class": directives.class_option,
    }

    def run(self) -> list[nodes.Node]:
        self.assert_has_content()
        note_type = (self.options.get("type") or "tip").strip().lower()
        default_titles = {
            "tip": "Chef's Tip",
            "pairing": "Serving & Pairing",
            "storage": "Storage",
            "swap": "Ingredient Swap",
            "make-ahead": "Make Ahead",
            "note": "Baker's Note",
        }
        title = (
            self.options.get("title")
            or (self.arguments[0].strip() if self.arguments else "")
            or default_titles.get(note_type, "Kitchen Note")
        )
        node = recipe_note_node()
        node["classes"] = ["saffron-note", f"saffron-note-{_slugify(note_type)}", *self.options.get("class", [])]
        node["note_type"] = note_type
        node["title"] = title
        self.state.nested_parse(self.content, self.content_offset, node)
        return [node]


class RecipeIndexDirective(Directive):
    """Interactive food-blog recipe finder & filter grid (``.. recipe-index::``)."""

    optional_arguments = 1
    final_argument_whitespace = True
    has_content = False
    option_spec = {
        "title": directives.unchanged,
        "course": directives.unchanged,
        "diet": directives.unchanged,
        "tag": directives.unchanged,
        "cuisine": directives.unchanged,
        "columns": directives.positive_int,
        "show-filters": directives.unchanged,
        "group-by-subcategory": directives.unchanged,
        "limit": directives.positive_int,
        "class": directives.class_option,
    }

    def run(self) -> list[nodes.Node]:
        raw_show = str(self.options.get("show-filters", "true")).strip().lower()
        show_filters = raw_show not in {"false", "0", "no", "off"}
        node = recipe_index_node()
        node["classes"] = ["saffron-recipe-index", *self.options.get("class", [])]
        node["title"] = self.options.get("title") or (self.arguments[0].strip() if self.arguments else "")
        node["filter_course"] = (self.options.get("course") or "").strip().lower()
        node["filter_diets"] = [d.lower() for d in _split_csv_list(self.options.get("diet"))]
        node["filter_tags"] = [t.lower() for t in _split_csv_list(self.options.get("tag"))]
        node["filter_cuisine"] = (self.options.get("cuisine") or "").strip().lower()
        node["columns"] = self.options.get("columns") or 3
        node["show_filters"] = show_filters
        raw_group = str(self.options.get("group-by-subcategory", "false")).strip().lower()
        node["group_by_subcategory"] = raw_group in {"true", "1", "yes", "on"}
        node["limit"] = self.options.get("limit")
        return [node]


# ---------------------------------------------------------------------------
# Inline Roles (:qty: and :timer:)
# ---------------------------------------------------------------------------
class QtyRole(SphinxRole):
    """Inline live-scaling quantity role, e.g. ``:qty:`250 g``` or ``:qty:`1,5 kg```."""

    def run(self) -> tuple[list[nodes.Node], list[nodes.system_message]]:
        raw = self.text.strip()
        qty = parse_quantity(raw)
        node = recipe_qty_node(raw, raw)
        node["raw"] = raw
        node["value"] = qty.value
        node["max_value"] = qty.max_value
        node["unit"] = qty.unit
        node["dimension"] = qty.dimension
        node["decimal_style"] = qty.decimal_style
        node["scalable"] = qty.scalable
        node["classes"] = ["saffron-inline-qty"]
        return [node], []


class TimerRole(SphinxRole):
    """Inline interactive kitchen timer pill role, e.g. ``:timer:`25 min```."""

    def run(self) -> tuple[list[nodes.Node], list[nodes.system_message]]:
        raw = self.text.strip()
        seconds = parse_duration_seconds(raw) or 60
        node = recipe_timer_node(raw, raw)
        node["raw"] = raw
        node["seconds"] = seconds
        node["classes"] = ["saffron-timer-pill"]
        return [node], []


# ---------------------------------------------------------------------------
# Environment Lifecycle Hooks
# ---------------------------------------------------------------------------
def _on_env_purge_doc(app: Any, env: Any, docname: str) -> None:
    store = getattr(env, "doxtr_saffron_recipes", None)
    if store and docname in store:
        del store[docname]


def _on_env_merge_info(app: Any, env: Any, docnames: set[str], other: Any) -> None:
    store = _ensure_recipe_store(env)
    other_store = getattr(other, "doxtr_saffron_recipes", None) or {}
    for docname in docnames:
        if docname in other_store:
            store[docname] = list(other_store[docname])


def _filter_recipes_for_index(recipes: list[dict[str, Any]], idx_node: recipe_index_node) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    f_course = idx_node.get("filter_course") or ""
    f_diets = set(idx_node.get("filter_diets") or ())
    f_tags = set(idx_node.get("filter_tags") or ())
    f_cuisine = idx_node.get("filter_cuisine") or ""

    for rec in recipes:
        if f_course:
            rec_course_keys = {
                str(c).strip().lower()
                for c in (
                    *(rec.get("category_keys") or ()),
                    *(rec.get("course_keys") or ()),
                    *(rec.get("courses") or ()),
                    rec.get("course_key") or "",
                    rec.get("course") or "",
                )
                if str(c).strip()
            }
            if f_course not in rec_course_keys:
                continue
        if f_cuisine and str(rec.get("cuisine") or "").lower() != f_cuisine:
            continue
        if f_diets:
            rec_diets = {d.lower() for d in rec.get("diets") or ()}
            if not f_diets.issubset(rec_diets):
                continue
        if f_tags:
            rec_tags = {t.lower() for t in rec.get("tags") or ()}
            if not f_tags.issubset(rec_tags):
                continue
        out.append(rec)

    limit = idx_node.get("limit")
    if limit:
        out = out[: int(limit)]
    return out


def _on_doctree_resolved(app: Any, doctree: Any, docname: str) -> None:
    """Resolve ``.. recipe-index::`` nodes with full cross-project recipe list and URIs."""
    index_nodes = list(doctree.findall(recipe_index_node))
    if not index_nodes:
        return
    all_recipes = collect_all_recipes(app.env)
    builder = app.builder
    for idx_node in index_nodes:
        matched = _filter_recipes_for_index(all_recipes, idx_node)
        resolved: list[dict[str, Any]] = []
        for rec in matched:
            copy_rec = dict(rec)
            target_doc = str(rec.get("docname") or "")
            rec_id = str(rec.get("id") or "")
            try:
                rel_uri = builder.get_relative_uri(docname, target_doc)
            except Exception:
                rel_uri = f"{target_doc}.html"
            if rec_id:
                copy_rec["href"] = f"{rel_uri}#{rec_id}"
            else:
                copy_rec["href"] = rel_uri
            img_rel = str(rec.get("image") or "")
            if img_rel:
                img_name = Path(img_rel).name
                prefix = "../" * docname.count("/")
                copy_rec["image_href"] = f"{prefix}_images/{img_name}"
                copy_rec["image_rel"] = img_rel
            else:
                copy_rec["image_href"] = ""
                copy_rec["image_rel"] = ""
            resolved.append(copy_rec)
        idx_node["resolved_recipes"] = resolved


def _resolve_built_image_url(
    meta: dict[str, str],
    builder_images: dict[str, str],
    *,
    public_base: str = "",
    rel_prefix: str = "",
) -> str:
    rel = str(meta.get("rel") or "").strip()
    if rel:
        dest_name = builder_images.get(rel) or Path(rel).name
        if public_base:
            return f"{public_base}/_images/{dest_name}"
        return f"{rel_prefix}_images/{dest_name}"
    return str(meta.get("url") or "").strip()


def _on_html_page_context_jsonld(
    app: Any,
    pagename: str,
    templatename: str,
    context: dict[str, Any],
    doctree: Any,
) -> None:
    """Inject schema.org/Recipe JSON-LD into HTML pages only (never EPUB)."""
    builder = getattr(app, "builder", None)
    if builder is None:
        return
    bname = str(getattr(builder, "name", "") or "").lower()
    if bname.startswith("epub"):
        return
    if getattr(builder, "format", None) != "html":
        return
    if not bool(getattr(app.config, "doxtr_theme_saffron_jsonld", True)):
        return

    store = getattr(app.env, "doxtr_saffron_recipes", None) or {}
    page_recipes = store.get(pagename) or []
    if not page_recipes:
        return

    import json

    builder_images = dict(getattr(builder, "images", None) or {})
    prefix = "../" * pagename.count("/")
    scripts: list[str] = []
    for rec in page_recipes:
        img_url = None
        if rec.get("image"):
            dest_name = builder_images.get(rec["image"]) or Path(rec["image"]).name
            img_url = f"{prefix}_images/{dest_name}"
        extra_urls = [
            {
                "url": _resolve_built_image_url(ex, builder_images, rel_prefix=prefix),
                "alt": str(ex.get("alt") or ""),
            }
            for ex in (rec.get("extra_images") or [])
        ] or None
        raw_step_imgs = rec.get("step_images") or []
        step_urls = (
            [
                [
                    {
                        "url": _resolve_built_image_url(si, builder_images, rel_prefix=prefix),
                        "alt": str(si.get("alt") or ""),
                    }
                    for si in s_list
                ]
                for s_list in raw_step_imgs
            ]
            if any(raw_step_imgs)
            else None
        )
        ld = saffron_to_schema_jsonld(
            rec,
            base_schema=rec.get("schema_jsonld"),
            image_url=img_url,
            extra_image_urls=extra_urls,
            step_image_urls=step_urls,
        )
        # Safely escape </ to prevent script breakout
        raw_json = json.dumps(ld, ensure_ascii=False).replace("</", r"<\/")
        scripts.append(f'<script type="application/ld+json">{raw_json}</script>')

    if scripts:
        existing_meta = str(context.get("metatags", "") or "")
        context["metatags"] = existing_meta + "\n" + "\n".join(scripts) + "\n"


def _on_build_finished_export_jsonld(app: Any, exception: Exception | None) -> None:
    """Export standalone ``_static/recipes/<recipe-id>.jsonld`` and optional ``api/v1/catalog.json``."""
    if exception is not None:
        return
    builder = getattr(app, "builder", None)
    if builder is None:
        return
    bname = str(getattr(builder, "name", "") or "").lower()
    if bname.startswith("epub"):
        return
    if getattr(builder, "format", None) != "html":
        return
    export_jsonld = bool(getattr(app.config, "doxtr_theme_saffron_export_jsonld", True))
    export_catalog = bool(getattr(app.config, "doxtr_theme_saffron_export_catalog_api", False))
    if not export_jsonld and not export_catalog:
        return

    recipes = collect_all_recipes(app.env)
    if not recipes:
        return
    outdir = getattr(app, "outdir", None)
    if not outdir:
        return
    import hashlib
    from datetime import datetime, timezone

    out_path = Path(str(outdir))
    public_base = str(getattr(app.config, "doxtr_theme_saffron_public_base_url", "") or "").strip().rstrip("/")
    builder_images = dict(getattr(builder, "images", None) or {})
    target_dir = out_path / "_static" / "recipes"
    if export_jsonld:
        target_dir.mkdir(parents=True, exist_ok=True)

    catalog_entries: list[dict[str, Any]] = []
    for rec in recipes:
        rid = str(rec.get("id") or _slugify(rec.get("title") or "recipe")).strip()
        docname = str(rec.get("docname") or "").strip("/")
        img_rel = str(rec.get("image") or "")
        img_name = (builder_images.get(img_rel) or Path(img_rel).name) if img_rel else ""
        abs_img_url = f"{public_base}/_images/{img_name}" if (public_base and img_name) else (f"_images/{img_name}" if img_name else "")
        page_url = f"{public_base}/{docname}.html#{rid}" if public_base else f"{docname}.html#{rid}"
        jsonld_url = f"{public_base}/_static/recipes/{rid}.jsonld" if public_base else f"_static/recipes/{rid}.jsonld"

        extra_meta = list(rec.get("extra_images") or [])
        resolved_extra_objs = [
            {
                "url": _resolve_built_image_url(ex, builder_images, public_base=public_base),
                "alt": str(ex.get("alt") or ""),
            }
            for ex in extra_meta
        ]
        resolved_extra_urls = [x["url"] for x in resolved_extra_objs if x["url"]]

        step_meta = list(rec.get("step_images") or [])
        resolved_step_objs = [
            [
                {
                    "url": _resolve_built_image_url(si, builder_images, public_base=public_base),
                    "alt": str(si.get("alt") or ""),
                }
                for si in s_list
            ]
            for s_list in step_meta
        ]
        step_images_count = sum(len(lst) for lst in resolved_step_objs)

        raw_ld = rec.get("schema_jsonld") or saffron_to_schema_jsonld(rec)
        ld = dict(raw_ld)
        if rec.get("in_language"):
            ld["inLanguage"] = str(rec["in_language"])
        if rec.get("alternate_names"):
            merged_alt: list[str] = []
            raw_existing = ld.get("alternateName")
            if isinstance(raw_existing, list):
                merged_alt.extend(str(x) for x in raw_existing if x)
            elif isinstance(raw_existing, str) and raw_existing.strip():
                merged_alt.append(raw_existing.strip())
            for x in rec["alternate_names"]:
                sx = str(x or "").strip()
                if sx and sx != str(ld.get("name") or "") and sx not in merged_alt:
                    merged_alt.append(sx)
            if merged_alt:
                ld["alternateName"] = merged_alt
        if isinstance(rec.get("translations"), dict) and rec["translations"]:
            props_list = list(ld.get("additionalProperty") or [])
            props_list = [p for p in props_list if not (isinstance(p, dict) and p.get("name") == "translations")]
            props_list.append(
                {
                    "@type": "PropertyValue",
                    "name": "translations",
                    "value": json.dumps(rec["translations"], ensure_ascii=False),
                }
            )
            ld["additionalProperty"] = props_list
        if public_base:
            ld["url"] = page_url
        if abs_img_url:
            title_str = str(rec.get("title") or "")
            hero_alt = str(rec.get("image_alt") or title_str)
            if resolved_extra_objs:
                hero_obj: dict[str, Any] = {"@type": "ImageObject", "url": abs_img_url}
                if hero_alt and hero_alt != title_str:
                    hero_obj["caption"] = hero_alt
                img_arr: list[dict[str, Any]] = [hero_obj]
                for ex in resolved_extra_objs:
                    if not ex["url"]:
                        continue
                    ex_obj: dict[str, Any] = {"@type": "ImageObject", "url": ex["url"]}
                    if ex["alt"] and ex["alt"] != title_str:
                        ex_obj["caption"] = ex["alt"]
                    img_arr.append(ex_obj)
                ld["image"] = img_arr
            elif public_base:
                existing_img = ld.get("image")
                if isinstance(existing_img, dict):
                    img_copy = dict(existing_img)
                    img_copy.setdefault("@type", "ImageObject")
                    img_copy["url"] = abs_img_url
                    ld["image"] = img_copy
                elif not (isinstance(existing_img, str) and existing_img.startswith(("http://", "https://"))):
                    ld["image"] = {"@type": "ImageObject", "url": abs_img_url}
        if isinstance(ld.get("recipeInstructions"), list) and step_images_count:
            new_inst: list[Any] = []
            step_idx = 0
            for inst in ld["recipeInstructions"]:
                if isinstance(inst, dict) and inst.get("@type") != "HowToTip":
                    inst_copy = dict(inst)
                    if step_idx < len(resolved_step_objs) and resolved_step_objs[step_idx]:
                        s_arr: list[dict[str, Any]] = []
                        for si in resolved_step_objs[step_idx]:
                            if not si["url"]:
                                continue
                            s_obj: dict[str, Any] = {"@type": "ImageObject", "url": si["url"]}
                            if si["alt"]:
                                s_obj["caption"] = si["alt"]
                            s_arr.append(s_obj)
                        if len(s_arr) == 1:
                            inst_copy["image"] = s_arr[0]
                        elif len(s_arr) > 1:
                            inst_copy["image"] = s_arr
                    new_inst.append(inst_copy)
                    step_idx += 1
                else:
                    new_inst.append(inst)
            ld["recipeInstructions"] = new_inst

        ld_text = json.dumps(ld, ensure_ascii=False, indent=2) + "\n"
        digest = hashlib.sha256(ld_text.encode("utf-8")).hexdigest()
        if export_jsonld:
            (target_dir / f"{rid}.jsonld").write_text(ld_text, encoding="utf-8")

        if export_catalog:
            catalog_entries.append(
                {
                    "id": rid,
                    "title": str(rec.get("title") or ""),
                    "in_language": str(rec.get("in_language") or "en"),
                    "localized_name": str(rec.get("localized_name") or ""),
                    "localized_names": dict(rec.get("localized_names") or {}),
                    "alternate_names": list(rec.get("alternate_names") or []),
                    "search_terms": list(rec.get("search_terms") or []),
                    "translations": dict(rec.get("translations") or {}),
                    "subtitle": str(rec.get("subtitle") or ""),
                    "summary": str(rec.get("summary") or ""),
                    "course": str(rec.get("course") or ""),
                    "courses": list(rec.get("courses") or ([rec["course"]] if rec.get("course") else [])),
                    "course_key": str(rec.get("course_key") or rec.get("course") or "").lower(),
                    "course_keys": list(rec.get("course_keys") or ([str(rec.get("course_key") or rec.get("course") or "").lower()] if (rec.get("course_key") or rec.get("course")) else [])),
                    "category_keys": list(rec.get("category_keys") or category_match_keys(list(rec.get("course_keys") or rec.get("courses") or ([rec["course"]] if rec.get("course") else [])))),
                    "cuisine": str(rec.get("cuisine") or ""),
                    "difficulty": str(rec.get("difficulty") or ""),
                    "difficulty_key": str(rec.get("difficulty_key") or rec.get("difficulty") or "").lower(),
                    "diets": list(rec.get("diets") or []),
                    "allergens": list(rec.get("allergens") or []),
                    "tags": list(rec.get("tags") or []),
                    "nutrition_summary": rec.get("nutrition_summary") or {},
                    "base_servings": float(rec.get("base_servings") or 4.0),
                    "yield_unit": str(rec.get("yield_unit") or "servings"),
                    "prep_min": rec.get("prep_min"),
                    "cook_min": rec.get("cook_min"),
                    "total_min": rec.get("total_min"),
                    "date_published": str(rec.get("date") or ""),
                    "ingredient_names": list(rec.get("ingredient_names") or []),
                    "image_url": abs_img_url,
                    "extra_image_urls": resolved_extra_urls,
                    "extra_images_count": len(resolved_extra_urls),
                    "step_images_count": step_images_count,
                    "page_url": page_url,
                    "jsonld_url": jsonld_url,
                    "sha256": digest,
                }
            )

    if export_catalog:
        api_dir = out_path / "api" / "v1"
        api_dir.mkdir(parents=True, exist_ok=True)
        catalog_payload = {
            "schema_version": 1,
            "generated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "base_url": public_base,
            "count": len(catalog_entries),
            "recipes": catalog_entries,
        }
        (api_dir / "catalog.json").write_text(
            json.dumps(catalog_payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )


def register_saffron_directives(app: Any) -> None:
    """Register all Saffron recipe nodes, visitors, directives, roles, and hooks."""
    from .renderers import register_saffron_node_visitors, register_saffron_transforms

    register_saffron_node_visitors(app)
    register_saffron_transforms(app)

    app.add_directive("recipe", RecipeDirective)
    app.add_directive("ingredients", IngredientsDirective)
    app.add_directive("steps", StepsDirective)
    app.add_directive("equipment", EquipmentDirective)
    app.add_directive("nutrition", NutritionDirective)
    app.add_directive("recipe-note", RecipeNoteDirective)
    app.add_directive("recipe-index", RecipeIndexDirective)

    app.add_role("qty", QtyRole())
    app.add_role("timer", TimerRole())

    app.connect("env-purge-doc", _on_env_purge_doc)
    app.connect("env-merge-info", _on_env_merge_info)
    app.connect("doctree-resolved", _on_doctree_resolved, priority=600)
    app.connect("html-page-context", _on_html_page_context_jsonld, priority=680)
    app.connect("build-finished", _on_build_finished_export_jsonld, priority=500)
