"""Recipe directives, inline roles, AST nodes, and environment index for Saffron."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from docutils import nodes
from docutils.parsers.rst import Directive, directives
from sphinx.util import logging
from sphinx.util.docutils import SphinxRole

from .quantities import (
    ParsedIngredient,
    canonical_unit,
    compute_mixed_nutrition,
    convert_unit,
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
class RecipeDirective(Directive):
    """Primary ``.. recipe:: <Title>`` directive creating a complete recipe card."""

    required_arguments = 1
    optional_arguments = 0
    final_argument_whitespace = True
    has_content = True
    option_spec = {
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
        "class": directives.class_option,
    }

    def run(self) -> list[nodes.Node]:
        env = self.state.document.settings.env
        config = env.config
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
                days, rem_d = divmod(total_min, 24 * 60)
                hrs, rem = divmod(rem_d, 60)
                segs = []
                if days:
                    segs.append(f"{days} d")
                if hrs:
                    segs.append(f"{hrs} h")
                if rem or not segs:
                    segs.append(f"{rem} min")
                total_raw = " ".join(segs)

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

        unit_system = str(getattr(config, "doxtr_theme_saffron_unit_system", "original") or "original")
        decimal_sep = str(getattr(config, "doxtr_theme_saffron_decimal_separator", "auto") or "auto")
        smart_units = bool(getattr(config, "doxtr_theme_saffron_smart_units", True))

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
        card["unit_system"] = unit_system
        card["decimal_sep"] = decimal_sep
        card["smart_units"] = smart_units
        card["docname"] = env.docname

        # Attach real nodes.image inside recipe_hero_node so Sphinx copies it across all builders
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

        # Parse inner directives and intro prose
        if self.content:
            inner = nodes.container()
            self.state.nested_parse(self.content, self.content_offset, inner)
            for child in list(inner.children):
                card += child

        # Assign sequential unique ingredient indices across all groups inside the recipe
        all_ingredients = _collect_ingredients_from_node(card)

        # Estimate combined raw ingredient weight (mass + 1 g/ml volume fallback)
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

        # Infer dominant decimal style from ingredient lines if config is "auto"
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

        # Stamp stable recipe identity & index onto inline timer pills for cross-page persistence
        timer_idx = 0
        for tnode in card.findall(recipe_timer_node):
            tnode["recipe_id"] = recipe_id
            tnode["recipe_title"] = title
            tnode["pill_index"] = timer_idx
            timer_idx += 1

        # Extract plain step strings for JSON-LD / search / index
        step_texts: list[str] = []
        for snode in card.findall(recipe_step_node):
            txt = " ".join(snode.astext().split())
            if txt:
                step_texts.append(txt)

        # Compute mixed-dish nutrition profiles (per-100g & arbitrary portion support)
        nutrition_rows: list[tuple[str, str]] = []
        primary_nutrition_profile: dict[str, Any] | None = None
        for nnode in card.findall(recipe_nutrition_node):
            explicit_total_g = parse_weight_grams(nnode.get("total_weight_raw"))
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
            if primary_nutrition_profile is None:
                primary_nutrition_profile = profile
            nutrition_rows.extend(nnode.get("rows", []))

        # Register in environment index for .. recipe-index:: and recipes-index.json
        store = _ensure_recipe_store(env)
        entries = store.setdefault(env.docname, [])
        record: dict[str, Any] = {
            "id": recipe_id,
            "docname": env.docname,
            "title": title,
            "subtitle": subtitle,
            "summary": summary,
            "base_servings": base_servings,
            "servings_raw": raw_servings,
            "yield_unit": yield_unit,
            "prep_raw": prep_raw,
            "cook_raw": cook_raw,
            "rest_raw": rest_raw,
            "total_raw": total_raw,
            "prep_min": prep_min,
            "cook_min": cook_min,
            "rest_min": rest_min,
            "total_min": total_min,
            "difficulty": difficulty,
            "course": course,
            "cuisine": cuisine,
            "diets": diets,
            "tags": tags,
            "season": season,
            "temp": temp_info,
            "image": image_rel,
            "image_alt": card["image_alt"],
            "author": author,
            "source": source,
            "date": date_str,
            "rating": rating_val,
            "ingredients": [
                {
                    "name": ing["name"],
                    "amount_raw": ing["amount_raw"],
                    "group": ing["group"],
                }
                for ing in all_ingredients
            ],
            "ingredient_names": [ing["name"] for ing in all_ingredients if ing["name"]],
            "steps_count": len(step_texts),
            "steps_plain": step_texts,
            "nutrition": [{"label": k, "value": v} for k, v in nutrition_rows],
            "nutrition_profile": primary_nutrition_profile,
            "estimated_weight_g": round(est_weight_opt, 2) if est_weight_opt else None,
            "iso_prep": format_iso_duration(prep_min),
            "iso_cook": format_iso_duration(cook_min),
            "iso_total": format_iso_duration(total_min),
        }
        # Replace existing entry with same id if re-read
        entries[:] = [e for e in entries if e.get("id") != recipe_id]
        entries.append(record)
        card["recipe_record"] = record

        return [card]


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
        "class": directives.class_option,
    }

    def run(self) -> list[nodes.Node]:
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
        ld: dict[str, Any] = {
            "@context": "https://schema.org/",
            "@type": "Recipe",
            "name": rec.get("title", ""),
        }
        if rec.get("summary"):
            ld["description"] = rec["summary"]
        if rec.get("author"):
            ld["author"] = {"@type": "Person", "name": rec["author"]}
        if rec.get("date"):
            ld["datePublished"] = rec["date"]
        if rec.get("course"):
            ld["recipeCategory"] = rec["course"]
        if rec.get("cuisine"):
            ld["recipeCuisine"] = rec["cuisine"]
        if rec.get("tags") or rec.get("diets"):
            ld["keywords"] = ", ".join(list(rec.get("diets") or []) + list(rec.get("tags") or []))
        if rec.get("servings_raw"):
            ld["recipeYield"] = rec["servings_raw"]
        if rec.get("iso_prep"):
            ld["prepTime"] = rec["iso_prep"]
        if rec.get("iso_cook"):
            ld["cookTime"] = rec["iso_cook"]
        if rec.get("iso_total"):
            ld["totalTime"] = rec["iso_total"]
        if rec.get("image"):
            prefix = "../" * pagename.count("/")
            ld["image"] = [f"{prefix}_images/{Path(rec['image']).name}"]
        ing_lines = []
        for ing in rec.get("ingredients") or []:
            amt = ing.get("amount_raw", "").strip()
            nm = ing.get("name", "").strip()
            ing_lines.append(f"{amt} {nm}".strip())
        if ing_lines:
            ld["recipeIngredient"] = ing_lines
        if rec.get("steps_plain"):
            ld["recipeInstructions"] = [
                {"@type": "HowToStep", "text": s} for s in rec["steps_plain"]
            ]
        if rec.get("rating") is not None:
            ld["aggregateRating"] = {
                "@type": "AggregateRating",
                "ratingValue": rec["rating"],
                "ratingCount": 1,
            }
        # Safely escape </ to prevent script breakout
        raw_json = json.dumps(ld, ensure_ascii=False).replace("</", r"<\/")
        scripts.append(f'<script type="application/ld+json">{raw_json}</script>')

    if scripts:
        existing_meta = str(context.get("metatags", "") or "")
        context["metatags"] = existing_meta + "\n" + "\n".join(scripts) + "\n"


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
