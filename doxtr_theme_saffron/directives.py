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

from .nutrition_db import (
    DEFAULT_DB_PATH,
    DEFAULT_NUTRITION_FIELDS,
    NutritionLookupEngine,
    compute_recipe_nutrition_from_ingredients,
)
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
    detect_recipe_format,
    load_schema_recipe,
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


ALL_RECIPE_NODES = (
    recipe_card_node,
    recipe_hero_node,
    recipe_ingredients_node,
    recipe_steps_node,
    recipe_step_node,
    recipe_equipment_node,
    recipe_nutrition_node,
    recipe_note_node,
    recipe_index_node,
    recipe_qty_node,
    recipe_timer_node,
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
    r"\b\d+(?:[.,]\d+)?\s*(?:days?|d|hours?|hrs?|hr|h|minutes?|mins?|min|seconds?|secs?|sec)"
    r"(?:\s+\d+(?:[.,]\d+)?\s*(?:hours?|hrs?|hr|h|minutes?|mins?|min|seconds?|secs?|sec))*\b"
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


def populate_card_from_schema(
    env: Any,
    card: recipe_card_node,
    model: dict[str, Any],
    *,
    source_file: Path | None = None,
) -> tuple[list[str], list[dict[str, str]]]:
    """Populate a ``recipe_card_node`` from a normalized Saffron schema model."""
    image_arg = str(model.get("image") or "").strip()
    image_rel = ""
    if image_arg:
        if image_arg.startswith(("http://", "https://", "data:")):
            hero = recipe_hero_node()
            hero["classes"] = ["saffron-recipe-hero-media"]
            img_node = nodes.image(
                uri=image_arg,
                alt=str(model.get("image_alt") or model.get("title") or ""),
                classes=["saffron-recipe-hero-img", "no-auto-image-adapt"],
            )
            hero += img_node
            card += hero
        else:
            img_uri = image_arg
            if source_file is not None:
                doc_dir = Path(env.doc2path(env.docname)).parent
                resolved = (source_file.parent / image_arg).resolve()
                if resolved.is_file():
                    img_uri = os.path.relpath(resolved, doc_dir).replace(os.sep, "/")
            relfn, _absfn = env.relfn2path(img_uri)
            image_rel = relfn
            hero = recipe_hero_node()
            hero["classes"] = ["saffron-recipe-hero-media"]
            img_node = nodes.image(
                uri=img_uri,
                alt=str(model.get("image_alt") or model.get("title") or ""),
                classes=["saffron-recipe-hero-img", "no-auto-image-adapt"],
            )
            env.images.add_file(env.docname, relfn)
            hero += img_node
            card += hero
    card["image"] = image_rel

    ing_items = list(model.get("ingredients") or [])
    if ing_items:
        ing_node = recipe_ingredients_node()
        ing_node["classes"] = ["saffron-ingredients-block"]
        ing_node["group"] = ""
        ing_node["items"] = ing_items
        card += ing_node

    step_strs = list(model.get("steps") or [])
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
            steps_node += snode
        card += steps_node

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

    all_ingredients = _collect_ingredients_from_node(card)

    est_weight_g = 0.0
    for ing in all_ingredients:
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
                all_ingredients,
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
    record: dict[str, Any] = {
        "id": recipe_id,
        "docname": env.docname,
        "title": title,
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
        "course": card["course"],
        "cuisine": card["cuisine"],
        "diets": list(card["diets"]),
        "tags": list(card["tags"]),
        "season": card["season"],
        "temp": card["temp"],
        "image": card["image"],
        "image_alt": card["image_alt"],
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
        "estimated_weight_g": round(est_weight_opt, 2) if est_weight_opt else None,
        "iso_prep": format_iso_duration(card["prep_min"]),
        "iso_cook": format_iso_duration(card["cook_min"]),
        "iso_total": format_iso_duration(card["total_min"]),
        "schema_format": schema_format,
        "schema_url": schema_url,
        "jsonld_href": jsonld_href,
    }
    record["schema_jsonld"] = saffron_to_schema_jsonld(
        record,
        base_schema=base_schema,
        image_url=(
            base_schema.get("image")
            if isinstance(base_schema, dict)
            and isinstance(base_schema.get("image"), str)
            and base_schema["image"].startswith(("http://", "https://"))
            else (f"../../_images/{Path(card['image']).name}" if card["image"] else None)
        ),
    )
    entries[:] = [e for e in entries if e.get("id") != recipe_id]
    entries.append(record)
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
    card = recipe_card_node()
    card["ids"] = [model["id"]]
    card["classes"] = ["saffron-recipe", *extra_classes]
    for key in (
        "title",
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
        card[key] = model[key]
    card["recipe_id"] = model["id"]
    card["nutrition_mode"] = str(model.get("nutrition_mode") or "")
    card["cooked_weight"] = str(model.get("cooked_weight") or "")
    card["unit_system"] = unit_system
    card["decimal_sep"] = decimal_sep
    card["smart_units"] = smart_units
    card["docname"] = env.docname

    equip_items, note_items = populate_card_from_schema(
        env, card, model, source_file=source_file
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
    return card, model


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
        course = (self.options.get("course") or self.options.get("category") or "").strip()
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
        if f_course and str(rec.get("course") or "").lower() != f_course:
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

    scripts: list[str] = []
    for rec in page_recipes:
        img_url = None
        if rec.get("image"):
            prefix = "../" * pagename.count("/")
            img_url = f"{prefix}_images/{Path(rec['image']).name}"
        ld = saffron_to_schema_jsonld(
            rec,
            base_schema=rec.get("schema_jsonld"),
            image_url=img_url,
        )
        # Safely escape </ to prevent script breakout
        raw_json = json.dumps(ld, ensure_ascii=False).replace("</", r"<\/")
        scripts.append(f'<script type="application/ld+json">{raw_json}</script>')

    if scripts:
        existing_meta = str(context.get("metatags", "") or "")
        context["metatags"] = existing_meta + "\n" + "\n".join(scripts) + "\n"


def _on_build_finished_export_jsonld(app: Any, exception: Exception | None) -> None:
    """Export standalone ``_static/recipes/<recipe-id>.jsonld`` files for HTML builds only."""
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
    if not bool(getattr(app.config, "doxtr_theme_saffron_export_jsonld", True)):
        return

    recipes = collect_all_recipes(app.env)
    if not recipes:
        return
    outdir = getattr(app, "outdir", None)
    if not outdir:
        return
    target_dir = Path(str(outdir)) / "_static" / "recipes"
    target_dir.mkdir(parents=True, exist_ok=True)
    for rec in recipes:
        rid = str(rec.get("id") or _slugify(rec.get("title") or "recipe")).strip()
        ld = rec.get("schema_jsonld") or saffron_to_schema_jsonld(rec)
        (target_dir / f"{rid}.jsonld").write_text(
            json.dumps(ld, ensure_ascii=False, indent=2) + "\n",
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
