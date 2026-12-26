"""Specialized multi-format renderers for Saffron recipe AST nodes.

Supports:
- HTML5 (interactive any-field recalculator, timers, cook mode, filterable index)
- EPUB3 (100% static, zero-JS, strict XML-well-formed XHTML)
- LaTeX / LuaLaTeX PDF (cookbook environments & macros with fallback definitions)
- Confluence (native ``confluence_panel`` + structured tables & lists)
- Hugo / AsciiDoc / Docx (clean standard docutils AST — zero ``unknown_visit`` warnings)
- Plain text / man / texinfo
"""

from __future__ import annotations

import html as _html
import json as _json
from pathlib import Path
import re
from typing import Any

from docutils import nodes
from sphinx import addnodes
from sphinx.transforms.post_transforms import SphinxPostTransform
from sphinx.writers.latex import LaTeXTranslator

from .allergens import ALLERGEN_CATALOG, ALLERGEN_LABELS
from .nutrition_filters import NUTRITION_PRESETS, compute_nutrition_metrics
from .i18n import (
    fold_text,
    get_allergen_labels,
    normalize_lang,
    t as i18n_t,
    translate_course_display,
    translate_enum_value,
)
from .schema_recipe import (
    CANONICAL_CATEGORY_TREE,
    category_match_keys,
    split_category_path,
)
from .directives import (
    recipe_card_node,
    recipe_equipment_node,
    recipe_gallery_node,
    recipe_hero_node,
    recipe_index_node,
    recipe_ingredients_node,
    recipe_latex_hook_node,
    recipe_note_node,
    recipe_nutrition_node,
    recipe_pdf_col_break_node,
    recipe_pdf_spread_node,
    recipe_qty_node,
    recipe_step_node,
    recipe_steps_node,
    recipe_timer_node,
)
from .quantities import format_number

# ---------------------------------------------------------------------------
# Shared Helpers
# ---------------------------------------------------------------------------
_LATEX_ESC = {
    "\\": r"\textbackslash{}",
    "{": r"\{",
    "}": r"\}",
    "$": r"\$",
    "&": r"\&",
    "#": r"\#",
    "^": r"\textasciicircum{}",
    "_": r"\_",
    "~": r"\textasciitilde{}",
    "%": r"\%",
}

_UNICODE_TO_TEX = {
    "°": r"\textdegree{}",
    "½": r"1/2",
    "⅓": r"1/3",
    "⅔": r"2/3",
    "¼": r"1/4",
    "¾": r"3/4",
    "⅛": r"1/8",
    "⅜": r"3/8",
    "⅝": r"5/8",
    "⅞": r"7/8",
    "×": r"\ensuremath{\times}",
    "≤": r"\ensuremath{\leq}",
    "≥": r"\ensuremath{\geq}",
    "–": r"\textendash{}",
    "—": r"\textemdash{}",
    "−": r"-",
    "’": r"'",
    "‘": r"'",
    "“": r"``",
    "”": r"''",
    "…": r"\ldots{}",
}


def _esc_latex(text: Any) -> str:
    out: list[str] = []
    for ch in str(text or ""):
        if ch in _LATEX_ESC:
            out.append(_LATEX_ESC[ch])
        elif ch in _UNICODE_TO_TEX:
            out.append(_UNICODE_TO_TEX[ch])
        else:
            out.append(ch)
    return "".join(out)


def _esc_html(text: Any) -> str:
    return _html.escape(str(text or ""), quote=True)


def _is_epub_translator(translator: Any) -> bool:
    builder = getattr(translator, "builder", None)
    bname = str(getattr(builder, "name", "") or "").lower()
    return bname.startswith("epub") or getattr(builder, "format", None) == "epub"


def _translator_lang(translator: Any, node: Any = None) -> str:
    if node is not None and node.get("lang"):
        return normalize_lang(str(node.get("lang")))
    builder = getattr(translator, "builder", None)
    cfg = getattr(builder, "config", None) if builder is not None else None
    return normalize_lang(getattr(cfg, "language", None))


def _fmt_servings_display(value: float, dec_sep: str = ".") -> str:
    return format_number(value, decimal_sep=dec_sep)


def _format_timer_label(raw: str, seconds: int) -> str:
    return raw.strip() or f"{max(1, seconds // 60)} min"


# ---------------------------------------------------------------------------
# HTML5 & EPUB3 Visitors (strictly separated via _is_epub_translator)
# ---------------------------------------------------------------------------
def _emit_meta_item_html(label: str, value: str, *, extra_attrs: str = "") -> str:
    return (
        f'<div class="saffron-meta-item"{extra_attrs}>'
        f'<span class="saffron-meta-label">{_esc_html(label)}</span>'
        f'<span class="saffron-meta-value">{_esc_html(value)}</span>'
        f"</div>"
    )


def _node_courses(obj: Any) -> list[str]:
    raw = obj.get("courses") if obj is not None else None
    out: list[str] = []
    seen: set[str] = set()
    if isinstance(raw, (list, tuple)):
        for c in raw:
            s = str(c or "").strip()
            if s and s.lower() not in seen:
                seen.add(s.lower())
                out.append(s)
    if not out and obj is not None:
        single = str(obj.get("course") or "").strip()
        if single:
            out.append(single)
    return out


def _node_course_keys(obj: Any, courses: list[str]) -> list[str]:
    raw = obj.get("course_keys") if obj is not None else None
    out: list[str] = []
    seen: set[str] = set()
    if isinstance(raw, (list, tuple)):
        for k in raw:
            s = str(k or "").strip().lower()
            if s and s not in seen:
                seen.add(s)
                out.append(s)
    if not out and obj is not None:
        ck = str(obj.get("course_key") or "").strip().lower()
        if ck:
            out.append(ck)
    if not out:
        for c in courses:
            s = c.strip().lower()
            if s and s not in seen:
                seen.add(s)
                out.append(s)
    return out


def html_visit_recipe_card_node(self: Any, node: recipe_card_node) -> None:
    lang = _translator_lang(self, node)
    alg_labels = get_allergen_labels(lang)
    title = str(node.get("title") or "")
    localized_name = str(node.get("localized_name") or "").strip()
    show_loc_name = bool(localized_name and fold_text(localized_name) != fold_text(title))
    subtitle = str(node.get("subtitle") or "")
    summary = str(node.get("summary") or "")
    rid = str(node.get("recipe_id") or "recipe")
    courses = _node_courses(node)
    course = courses[0] if courses else ""
    cuisine = str(node.get("cuisine") or "")
    difficulty = str(node.get("difficulty") or "")
    season = str(node.get("season") or "")
    diets = list(node.get("diets") or [])
    tags = list(node.get("tags") or [])
    author = str(node.get("author") or "")
    source = str(node.get("source") or "")
    date_str = str(node.get("date") or "")
    rating = node.get("rating")
    base_servings = float(node.get("base_servings") or 4.0)
    yield_unit = str(node.get("yield_unit") or "servings")
    dec_sep = str(node.get("effective_decimal_sep") or ".")
    smart_units = bool(node.get("smart_units", True))
    unit_system = str(node.get("unit_system") or "original")
    temp = node.get("temp")
    loc_span = f' <span class="saffron-localized-name">({_esc_html(localized_name)})</span>' if show_loc_name else ""

    if _is_epub_translator(self):
        # Strictly static, zero-JS, XML-well-formed EPUB3 recipe card
        self.body.append(f'<div class="saffron-epub-recipe" id="{_esc_html(rid)}">\n')
        if courses or cuisine:
            kicker = " · ".join(p for p in (*courses, cuisine) if p)
            self.body.append(f'<p class="saffron-epub-kicker">{_esc_html(kicker)}</p>\n')
        self.body.append(f'<h2 class="saffron-epub-title">{_esc_html(title)}{loc_span}</h2>\n')
        if subtitle:
            self.body.append(f'<p class="saffron-epub-subtitle">{_esc_html(subtitle)}</p>\n')
        if summary:
            self.body.append(f'<p class="saffron-epub-summary">{_esc_html(summary)}</p>\n')
        if diets or tags:
            badges = " · ".join(_esc_html(translate_enum_value(lang, "diets", b)) for b in diets)
            if tags:
                badges = " · ".join(p for p in (badges, " · ".join(_esc_html(t) for t in tags[:4])) if p)
            self.body.append(f'<p class="saffron-epub-badges">{badges}</p>\n')

        meta_rows: list[tuple[str, str]] = [
            (i18n_t(lang, "recipe.yield"), f"{_fmt_servings_display(base_servings, dec_sep)} {yield_unit}"),
        ]
        if node.get("prep_raw"):
            meta_rows.append((i18n_t(lang, "recipe.prep"), str(node["prep_raw"])))
        if node.get("cook_raw"):
            meta_rows.append((i18n_t(lang, "recipe.cook"), str(node["cook_raw"])))
        if node.get("rest_raw"):
            meta_rows.append((i18n_t(lang, "recipe.rest"), str(node["rest_raw"])))
        if node.get("total_raw"):
            meta_rows.append((i18n_t(lang, "recipe.total"), str(node["total_raw"])))
        if difficulty:
            meta_rows.append((i18n_t(lang, "recipe.difficulty"), difficulty))
        if temp:
            meta_rows.append((i18n_t(lang, "recipe.oven"), f"{temp['c']} °C / {temp['f']} °F"))
        rows_xhtml = "".join(
            f"<tr><th>{_esc_html(k)}</th><td>{_esc_html(v)}</td></tr>" for k, v in meta_rows
        )
        self.body.append(f'<table class="saffron-epub-meta"><tbody>{rows_xhtml}</tbody></table>\n')
        return

    # Rich Interactive HTML5 Recipe Card
    serv_display = _fmt_servings_display(base_servings, dec_sep)
    temp_attrs = ""
    if temp:
        temp_attrs = f' data-saffron-temp-c="{temp["c"]}" data-saffron-temp-f="{temp["f"]}"'
    self.body.append(
        f'<section class="saffron-recipe" id="{_esc_html(rid)}" '
        f'data-saffron-recipe="true" '
        f'data-recipe-id="{_esc_html(rid)}" '
        f'data-recipe-docname="{_esc_html(str(node.get("docname") or ""))}" '
        f'data-recipe-title="{_esc_html(title)}" '
        f'data-recipe-lang="{_esc_html(lang)}" '
        f'data-base-servings="{base_servings:g}" '
        f'data-yield-unit="{_esc_html(yield_unit)}" '
        f'data-decimal-sep="{_esc_html(dec_sep)}" '
        f'data-smart-units="{"true" if smart_units else "false"}" '
        f'data-unit-system="{_esc_html(unit_system)}"'
        f"{temp_attrs}>\n"
    )

    # Header / Editorial Hero Copy
    self.body.append('<header class="saffron-recipe-header">\n')
    kicker_parts = [*courses, *(p for p in (cuisine, season) if p)]
    if kicker_parts:
        self.body.append(
            '<div class="saffron-recipe-kicker">'
            + "".join(f'<span>{_esc_html(p)}</span>' for p in kicker_parts)
            + "</div>\n"
        )
    self.body.append(f'<h2 class="saffron-recipe-title">{_esc_html(title)}{loc_span}</h2>\n')
    if subtitle:
        self.body.append(f'<p class="saffron-recipe-subtitle">{_esc_html(subtitle)}</p>\n')
    if summary:
        self.body.append(f'<p class="saffron-recipe-summary">{_esc_html(summary)}</p>\n')
    in_lang = normalize_lang(str(node.get("in_language") or "en"))
    if lang != in_lang and not bool(node.get("has_translation")):
        self.body.append(
            f'<p class="saffron-fallback-badge">{_esc_html(i18n_t(lang, "recipe.shown_in_fallback").replace("{lang}", in_lang.upper()))}</p>\n'
        )

    byline_bits = []
    if author:
        byline_bits.append(f'{_esc_html(i18n_t(lang, "recipe.by"))} <strong>{_esc_html(author)}</strong>')
    if date_str:
        byline_bits.append(_esc_html(date_str))
    if source:
        byline_bits.append(f'{_esc_html(i18n_t(lang, "recipe.source"))}: {_esc_html(source)}')
    if rating is not None:
        full_stars = int(round(rating))
        stars = "★" * full_stars + "☆" * max(0, 5 - full_stars)
        byline_bits.append(f'<span class="saffron-rating" aria-label="Rating {rating:.1f} out of 5">{stars} {rating:.1f}</span>')
    if byline_bits:
        self.body.append(f'<div class="saffron-recipe-byline">{" · ".join(byline_bits)}</div>\n')

    if diets or tags:
        diet_html = "".join(
            f'<span class="saffron-pill saffron-pill-diet">{_esc_html(translate_enum_value(lang, "diets", d))}</span>' for d in diets
        )
        tag_html = "".join(
            f'<span class="saffron-pill saffron-pill-tag">#{_esc_html(t)}</span>' for t in tags
        )
        self.body.append(f'<div class="saffron-recipe-pills">{diet_html}{tag_html}</div>\n')
    rec_allergens = list(node.get("allergens") or [])
    if rec_allergens:
        a_labels = ", ".join(alg_labels.get(a, ALLERGEN_LABELS.get(a, a.title())) for a in rec_allergens)
        self.body.append(
            f'<div class="saffron-recipe-allergens" aria-label="{_esc_html(i18n_t(lang, "board.allergens"))}">'
            f'<span class="saffron-pill saffron-pill-allergen">{_esc_html(i18n_t(lang, "recipe.contains"))} {_esc_html(a_labels)}</span>'
            f'</div>\n'
        )

    # Metadata bar
    meta_items: list[str] = []
    if node.get("prep_raw"):
        meta_items.append(_emit_meta_item_html(i18n_t(lang, "recipe.prep"), str(node["prep_raw"])))
    if node.get("cook_raw"):
        meta_items.append(_emit_meta_item_html(i18n_t(lang, "recipe.cook"), str(node["cook_raw"])))
    if node.get("rest_raw"):
        meta_items.append(_emit_meta_item_html(i18n_t(lang, "recipe.rest"), str(node["rest_raw"])))
    if node.get("total_raw"):
        meta_items.append(_emit_meta_item_html(i18n_t(lang, "recipe.total"), str(node["total_raw"])))
    if difficulty:
        meta_items.append(_emit_meta_item_html(i18n_t(lang, "recipe.level"), difficulty))
    if temp:
        meta_items.append(
            f'<div class="saffron-meta-item" data-saffron-temp-display '
            f'data-temp-c="{temp["c"]}" data-temp-f="{temp["f"]}">'
            f'<span class="saffron-meta-label">{_esc_html(i18n_t(lang, "recipe.oven"))}</span>'
            f'<span class="saffron-meta-value" data-saffron-temp-value>{temp["c"]} °C</span>'
            f"</div>"
        )
    if meta_items:
        self.body.append(f'<div class="saffron-meta-bar">{"".join(meta_items)}</div>\n')

    self.body.append("</header>\n")

    # Interactive Scaling & Action Toolbar
    self.body.append(
        '<div class="saffron-toolbar" role="region" aria-label="Recipe scaling and tools">\n'
        '  <div class="saffron-toolbar-group saffron-servings-control">\n'
        f'    <label class="saffron-toolbar-label" for="servings-{_esc_html(rid)}">{_esc_html(i18n_t(lang, "recipe.yield"))}</label>\n'
        '    <div class="saffron-stepper">\n'
        f'      <button type="button" class="saffron-step-btn" data-saffron-servings-dec aria-label="{_esc_html(i18n_t(lang, "recipe.decrease_yield"))}">−</button>\n'
        f'      <input id="servings-{_esc_html(rid)}" class="saffron-servings-input" type="text" inputmode="decimal" '
        f'data-saffron-servings-input value="{_esc_html(serv_display)}" aria-label="{_esc_html(yield_unit)}" />\n'
        f'      <button type="button" class="saffron-step-btn" data-saffron-servings-inc aria-label="{_esc_html(i18n_t(lang, "recipe.increase_yield"))}">+</button>\n'
        '    </div>\n'
        f'    <span class="saffron-yield-unit">{_esc_html(yield_unit)}</span>\n'
        '  </div>\n'
        '  <div class="saffron-toolbar-group saffron-presets" role="group" aria-label="Scale presets">\n'
        '    <button type="button" class="saffron-chip-btn" data-saffron-preset="0.5">½×</button>\n'
        '    <button type="button" class="saffron-chip-btn is-active" data-saffron-preset="1">1×</button>\n'
        '    <button type="button" class="saffron-chip-btn" data-saffron-preset="1.5">1.5×</button>\n'
        '    <button type="button" class="saffron-chip-btn" data-saffron-preset="2">2×</button>\n'
        '    <button type="button" class="saffron-chip-btn" data-saffron-preset="3">3×</button>\n'
        '  </div>\n'
        '  <div class="saffron-toolbar-group saffron-unit-switch" role="group" aria-label="Unit system">\n'
        f'    <button type="button" class="saffron-unit-btn{" is-active" if unit_system == "original" else ""}" data-saffron-unit-mode="original">{_esc_html(i18n_t(lang, "recipe.orig"))}</button>\n'
        f'    <button type="button" class="saffron-unit-btn{" is-active" if unit_system == "metric" else ""}" data-saffron-unit-mode="metric">{_esc_html(i18n_t(lang, "recipe.metric"))}</button>\n'
        f'    <button type="button" class="saffron-unit-btn{" is-active" if unit_system == "us" else ""}" data-saffron-unit-mode="us">{_esc_html(i18n_t(lang, "recipe.us"))}</button>\n'
        '  </div>\n'
    )
    jsonld_href = str(node.get("jsonld_href") or "")
    export_jsonld = bool(node.get("export_jsonld", True))
    jsonld_btn = (
        f'    <a class="saffron-action-btn saffron-jsonld-download" href="{_esc_html(jsonld_href)}" '
        f'download="{_esc_html(rid)}.jsonld" data-saffron-download-jsonld '
        f'title="{_esc_html(i18n_t(lang, "recipe.jsonld_dl_title"))}">{_esc_html(i18n_t(lang, "recipe.jsonld_dl"))}</a>\n'
        if export_jsonld and jsonld_href
        else ""
    )
    kitchen_connect = bool(node.get("kitchen_connect", False))
    send_kitchen_btn = (
        f'    <button type="button" class="saffron-action-btn saffron-send-kitchen-btn" '
        f'data-saffron-send-kitchen="{_esc_html(rid)}" data-saffron-jsonld-href="{_esc_html(jsonld_href)}" '
        f'title="{_esc_html(i18n_t(lang, "recipe.send_kitchen_title"))}">{_esc_html(i18n_t(lang, "recipe.send_kitchen"))}</button>\n'
        if kitchen_connect
        else ""
    )
    personal_bar = ""
    if kitchen_connect:
        star_btns = "".join(
            f'<button type="button" class="saffron-star-btn" data-saffron-rate-star="{i}" '
            f'aria-pressed="false" aria-label="Rate {i} out of 5 stars">☆</button>'
            for i in range(1, 6)
        )
        personal_bar = (
            f'<div class="saffron-personal-bar" data-saffron-personal-bar="{_esc_html(rid)}">\n'
            f'  <button type="button" class="saffron-personal-fav" data-saffron-fav-btn '
            f'aria-pressed="false">{_esc_html(i18n_t(lang, "recipe.favorite"))}</button>\n'
            f'  <div class="saffron-personal-stars" role="group" aria-label="Rating">{star_btns}</div>\n'
            f'  <button type="button" class="saffron-personal-yield-btn" data-saffron-save-yield>'
            f'{_esc_html(i18n_t(lang, "recipe.save_yield"))}</button>\n'
            '  <span class="saffron-personal-sync-badge" data-saffron-pi-badge hidden></span>\n'
            '</div>\n'
        )
    self.body.append(
        '  <div class="saffron-toolbar-group saffron-actions">\n'
        f'    <button type="button" class="saffron-action-btn" data-saffron-cook-mode aria-pressed="false" title="{_esc_html(i18n_t(lang, "recipe.cook_mode_title"))}">{_esc_html(i18n_t(lang, "recipe.cook_mode"))}</button>\n'
        f'    <button type="button" class="saffron-action-btn" data-saffron-copy-list title="{_esc_html(i18n_t(lang, "recipe.copy_list_title"))}">{_esc_html(i18n_t(lang, "recipe.copy_list"))}</button>\n'
        f'    <button type="button" class="saffron-action-btn" data-saffron-print title="{_esc_html(i18n_t(lang, "recipe.print_title"))}">{_esc_html(i18n_t(lang, "recipe.print"))}</button>\n'
        f'    <button type="button" class="saffron-action-btn saffron-plan-add-btn" data-saffron-plan-add="{_esc_html(rid)}" title="{_esc_html(i18n_t(lang, "recipe.add_plan_title"))}">{_esc_html(i18n_t(lang, "recipe.add_plan"))}</button>\n'
        f'    <button type="button" class="saffron-action-btn saffron-remix-btn" data-saffron-remix-recipe="{_esc_html(rid)}" title="{_esc_html(i18n_t(lang, "recipe.remix_title"))}">{_esc_html(i18n_t(lang, "recipe.remix"))}</button>\n'
        + send_kitchen_btn
        + jsonld_btn
        + '  </div>\n'
        '</div>\n'
        '<div class="saffron-scale-status" data-saffron-scale-status hidden aria-live="polite">\n'
        '  <span class="saffron-scale-status-text" data-saffron-scale-status-text></span>\n'
        f'  <button type="button" class="saffron-reset-btn" data-saffron-reset>{_esc_html(i18n_t(lang, "recipe.reset_1x"))}</button>\n'
        '</div>\n'
        + personal_bar
    )


def html_depart_recipe_card_node(self: Any, node: recipe_card_node) -> None:
    lang = _translator_lang(self, node)
    schema_url = str(node.get("schema_url") or "https://schema.org/Recipe")
    if _is_epub_translator(self):
        self.body.append(
            f'<p class="saffron-epub-schema">{_esc_html(i18n_t(lang, "recipe.standard"))}: '
            f'<a href="{_esc_html(schema_url)}">schema.org/Recipe</a></p>\n'
            "</div>\n"
        )
    else:
        rid = str(node.get("recipe_id") or "recipe")
        fmt_raw = str(node.get("schema_format") or "none").lower()
        fmt_labels = {
            "json-ld": "JSON-LD",
            "microdata": "Microdata",
            "rdfa": "RDFa",
            "turtle": "RDF/Turtle",
            "rdfxml": "RDF/XML",
            "nt": "RDF/N-Triples",
            "n3": "RDF/N3",
            "trig": "RDF/TriG",
            "nquads": "RDF/N-Quads",
            "none": "Plain / RST",
        }
        fmt_label = fmt_labels.get(fmt_raw, fmt_raw.upper())
        jsonld_href = str(node.get("jsonld_href") or "")
        export_jsonld = bool(node.get("export_jsonld", True))
        dl_link = (
            f'<a class="saffron-schema-dl" href="{_esc_html(jsonld_href)}" '
            f'download="{_esc_html(rid)}.jsonld" data-saffron-schema-download>'
            f'{_esc_html(i18n_t(lang, "recipe.download_jsonld", id=rid))}</a>'
            if export_jsonld and jsonld_href
            else ""
        )
        self.body.append(
            '<footer class="saffron-schema-footer">\n'
            '  <span class="saffron-schema-meta">'
            f'{_esc_html(i18n_t(lang, "recipe.standard"))}: <a href="{_esc_html(schema_url)}" target="_blank" rel="noopener noreferrer" '
            'data-saffron-schema-link title="schema.org/Recipe">'
            'schema.org/Recipe</a> '
            f'<span class="saffron-schema-fmt">({_esc_html(fmt_label)})</span>'
            '</span>\n'
            f'  {dl_link}\n'
            '</footer>\n'
            '</section>\n'
        )


def html_visit_recipe_hero_node(self: Any, node: recipe_hero_node) -> None:
    cls = "saffron-epub-hero" if _is_epub_translator(self) else "saffron-recipe-hero"
    self.body.append(f'<div class="{cls}">\n')


def html_depart_recipe_hero_node(self: Any, node: recipe_hero_node) -> None:
    self.body.append("</div>\n")


def html_visit_recipe_gallery_node(self: Any, node: recipe_gallery_node) -> None:
    cls = "saffron-epub-gallery" if _is_epub_translator(self) else "saffron-recipe-gallery"
    self.body.append(f'<div class="{cls}" aria-label="Additional photos">\n')


def html_depart_recipe_gallery_node(self: Any, node: recipe_gallery_node) -> None:
    self.body.append("</div>\n")


def html_visit_recipe_ingredients_node(self: Any, node: recipe_ingredients_node) -> None:
    lang = _translator_lang(self, node)
    items = list(node.get("items") or [])
    block_title = str(node.get("group") or "")

    # Preserve group ordering
    groups: list[tuple[str, list[dict[str, Any]]]] = []
    seen_map: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        grp = str(item.get("group") or block_title or "")
        if grp not in seen_map:
            bucket: list[dict[str, Any]] = []
            seen_map[grp] = bucket
            groups.append((grp, bucket))
        seen_map[grp].append(item)

    if _is_epub_translator(self):
        self.body.append('<div class="saffron-epub-ingredients">\n')
        self.body.append(f'<h3 class="saffron-epub-section-title">{_esc_html(i18n_t(lang, "recipe.ingredients"))}</h3>\n')
        for grp_name, grp_items in groups:
            if grp_name:
                self.body.append(f'<h4 class="saffron-epub-group-title">{_esc_html(grp_name)}</h4>\n')
            self.body.append('<ul class="saffron-epub-ing-list">\n')
            for ing in grp_items:
                amt = _esc_html(ing.get("amount_raw") or "")
                name = _esc_html(ing.get("name") or "")
                note = _esc_html(ing.get("note") or "")
                amt_html = f'<span class="saffron-epub-amt">{amt}</span> ' if amt else ""
                note_html = f' <span class="saffron-epub-note">({note})</span>' if note else ""
                self.body.append(f"<li>{amt_html}{name}{note_html}</li>\n")
            self.body.append("</ul>\n")
        self.body.append("</div>\n")
        raise nodes.SkipNode

    # Interactive HTML5 Ingredients Panel (every numeric field is editable!)
    ing_title = _esc_html(i18n_t(lang, "recipe.ingredients"))
    ing_hint = _esc_html(i18n_t(lang, "recipe.edit_to_scale"))
    anchor_lbl = _esc_html(i18n_t(lang, "recipe.anchor"))
    self.body.append(f'<aside class="saffron-ingredients-panel" aria-label="{ing_title}">\n')
    self.body.append(
        '<div class="saffron-panel-head">'
        f'<h3 class="saffron-panel-title">{ing_title}</h3>'
        f'<span class="saffron-panel-hint">{ing_hint}</span>'
        "</div>\n"
    )
    for grp_name, grp_items in groups:
        if grp_name:
            self.body.append(f'<h4 class="saffron-ing-group-title">{_esc_html(grp_name)}</h4>\n')
        self.body.append('<ul class="saffron-ing-list">\n')
        for ing in grp_items:
            idx = int(ing.get("index", 0))
            qty = ing.get("quantity") or {}
            scalable = bool(ing.get("scalable") and qty.get("value") is not None)
            name = str(ing.get("name") or "")
            note = str(ing.get("note") or "")
            amt_raw = str(ing.get("amount_raw") or "")

            note_html = f' <span class="saffron-ing-note">{_esc_html(note)}</span>' if note else ""
            if scalable:
                base_val = float(qty["value"])
                max_val = qty.get("max_value")
                unit = str(qty.get("unit") or "")
                dim = str(qty.get("dimension") or "")
                dec_s = str(qty.get("decimal_style") or ".")
                val_str = format_number(base_val, decimal_sep=dec_s)
                if max_val is not None:
                    val_str = f"{val_str}–{format_number(float(max_val), decimal_sep=dec_s)}"
                max_attr = f' data-base-max="{float(max_val):g}"' if max_val is not None else ""
                print_str = f"{val_str} {unit}".strip()
                self.body.append(
                    f'<li class="saffron-ing-row" data-saffron-ing-row data-ing-index="{idx}">'
                    f'<input type="checkbox" class="saffron-ing-check" data-saffron-ing-check aria-label="Mark {_esc_html(name)} ready" />'
                    f'<span class="saffron-qty-field">'
                    f'<input type="text" inputmode="decimal" class="saffron-qty-input" '
                    f'data-saffron-qty-input data-ing-index="{idx}" '
                    f'data-base-qty="{base_val:g}"{max_attr} '
                    f'data-base-unit="{_esc_html(unit)}" '
                    f'data-dimension="{_esc_html(dim)}" '
                    f'data-decimal-style="{_esc_html(dec_s)}" '
                    f'data-ingredient-name="{_esc_html(name)}" '
                    f'value="{_esc_html(val_str)}" '
                    f'aria-label="Quantity for {_esc_html(name)} (edit to rescale recipe)" '
                    f'title="Edit to scale the whole recipe from {_esc_html(name)}" />'
                    f'<span class="saffron-qty-unit" data-saffron-qty-unit>{_esc_html(unit)}</span>'
                    f'<span class="saffron-print-qty" data-saffron-print-qty>{_esc_html(print_str)}</span>'
                    f"</span>"
                    f'<span class="saffron-ing-text">'
                    f'<span class="saffron-ing-name">{_esc_html(name)}</span>{note_html}'
                    f'<span class="saffron-anchor-tag" data-saffron-anchor-tag hidden>{anchor_lbl}</span>'
                    f"</span>"
                    f"</li>\n"
                )
            else:
                self.body.append(
                    f'<li class="saffron-ing-row is-qualitative" data-saffron-ing-row data-ing-index="{idx}">'
                    f'<input type="checkbox" class="saffron-ing-check" data-saffron-ing-check aria-label="Mark {_esc_html(name)} ready" />'
                    f'<span class="saffron-qty-field is-static">{_esc_html(amt_raw or "—")}</span>'
                    f'<span class="saffron-ing-text">'
                    f'<span class="saffron-ing-name">{_esc_html(name)}</span>{note_html}'
                    f"</span>"
                    f"</li>\n"
                )
        self.body.append("</ul>\n")
    self.body.append("</aside>\n")
    raise nodes.SkipNode


def html_depart_recipe_ingredients_node(self: Any, node: recipe_ingredients_node) -> None:
    pass


def html_visit_recipe_steps_node(self: Any, node: recipe_steps_node) -> None:
    lang = _translator_lang(self, node)
    raw_t = str(node.get("title") or "").strip()
    title = raw_t if (raw_t and raw_t != "Instructions") else i18n_t(lang, "recipe.instructions")
    if _is_epub_translator(self):
        self.body.append('<div class="saffron-epub-steps">\n')
        self.body.append(f'<h3 class="saffron-epub-section-title">{_esc_html(title)}</h3>\n')
        self.body.append('<ol class="saffron-epub-step-list">\n')
    else:
        self.body.append('<div class="saffron-steps-panel">\n')
        self.body.append(f'<h3 class="saffron-panel-title">{_esc_html(title)}</h3>\n')
        self.body.append('<ol class="saffron-step-list">\n')


def html_depart_recipe_steps_node(self: Any, node: recipe_steps_node) -> None:
    self.body.append("</ol>\n</div>\n")


def html_visit_recipe_step_node(self: Any, node: recipe_step_node) -> None:
    num = int(node.get("number") or 1)
    if _is_epub_translator(self):
        self.body.append('<li class="saffron-epub-step">\n')
    else:
        self.body.append(
            f'<li class="saffron-step" data-saffron-step data-step-num="{num}">'
            f'<button type="button" class="saffron-step-num" data-saffron-step-toggle '
            f'aria-pressed="false" aria-label="Mark step {num} complete">{num}</button>'
            f'<div class="saffron-step-body">\n'
        )


def html_depart_recipe_step_node(self: Any, node: recipe_step_node) -> None:
    if _is_epub_translator(self):
        self.body.append("</li>\n")
    else:
        self.body.append("</div></li>\n")


def html_visit_recipe_equipment_node(self: Any, node: recipe_equipment_node) -> None:
    lang = _translator_lang(self, node)
    raw_t = str(node.get("title") or "").strip()
    title = raw_t if (raw_t and raw_t != "Equipment") else i18n_t(lang, "recipe.equipment")
    items = list(node.get("items") or [])
    if _is_epub_translator(self):
        self.body.append(
            f'<div class="saffron-epub-equipment"><h4 class="saffron-epub-group-title">{_esc_html(title)}</h4><ul>'
            + "".join(f"<li>{_esc_html(it)}</li>" for it in items)
            + "</ul></div>\n"
        )
    else:
        self.body.append(
            f'<div class="saffron-equipment"><h4 class="saffron-subhead">{_esc_html(title)}</h4>'
            '<ul class="saffron-chip-list">'
            + "".join(f'<li>{_esc_html(it)}</li>' for it in items)
            + "</ul></div>\n"
        )
    raise nodes.SkipNode


def html_depart_recipe_equipment_node(self: Any, node: recipe_equipment_node) -> None:
    pass


def _nutrition_weight_summary(profile: dict[str, Any], dec_sep: str = ".") -> str:
    total_g = profile.get("total_weight_g")
    if not total_g:
        return ""
    est_prefix = "est. " if profile.get("is_estimated") else ""
    total_str = format_number(float(total_g), decimal_sep=dec_sep) + " g"
    comps = profile.get("components") or []
    if comps:
        parts = []
        for comp in comps:
            cw = comp.get("weight_g")
            cw_str = format_number(float(cw), decimal_sep=dec_sep) + " g" if cw else ""
            nm = str(comp.get("name") or "")
            parts.append(f"{nm} {cw_str}".strip())
        return f"Mixed total: {total_str} ({' + '.join(parts)})"
    return f"Mixed total: {est_prefix}{total_str}"


def _format_ing_macros_preview(nutrients: dict[str, Any], dec_sep: str = ".") -> str:
    parts: list[str] = []
    if "calories" in nutrients:
        parts.append(f"{format_number(float(nutrients['calories']), decimal_sep=dec_sep)} kcal")
    for key, short in (("proteinContent", "P"), ("carbohydrateContent", "C"), ("fatContent", "F")):
        if key in nutrients:
            parts.append(f"{short} {format_number(float(nutrients[key]), decimal_sep=dec_sep)}g")
    return " · ".join(parts)


def _render_ingredient_breakdown_html(profile: dict[str, Any], dec_sep: str = ".", lang: str = "en") -> str:
    breakdown = list(profile.get("ingredient_breakdown") or [])
    matched_rows = [it for it in breakdown if it.get("status") == "matched"]
    if not matched_rows:
        return ""
    cov = dict(profile.get("coverage") or {})
    matched_n = int(cov.get("matched", len(matched_rows)))
    scalable_n = int(cov.get("scalable", len(matched_rows)))
    is_auto = bool(profile.get("is_auto_calculated"))
    status_text = i18n_t(lang, "recipe.auto_status" if is_auto else "recipe.manual_status")
    status_labels = {
        "skipped_medium": i18n_t(lang, "recipe.status_skipped_medium"),
        "skipped_pantry": i18n_t(lang, "recipe.status_skipped_pantry"),
        "qualitative": i18n_t(lang, "recipe.status_qualitative"),
        "unmatched": i18n_t(lang, "recipe.status_unmatched"),
    }
    row_html: list[str] = []
    for item in breakdown:
        idx = int(item.get("index", 0))
        status = str(item.get("status") or "")
        nm = _esc_html(item.get("name") or "")
        amt = _esc_html(item.get("amount_raw") or "")
        if status == "matched":
            food_nm = _esc_html(item.get("food_name") or "")
            src_short = str(item.get("source") or "").split("(", 1)[0].strip()
            grams_val = float(item.get("grams") or 0.0)
            grams_str = format_number(grams_val, decimal_sep=dec_sep)
            macros_txt = _esc_html(_format_ing_macros_preview(item.get("nutrients") or {}, dec_sep=dec_sep))
            w_reason = _esc_html(str(item.get("weight_reason") or "").replace("_", " "))
            row_html.append(
                f'<div class="saffron-nutr-bd-row" data-saffron-nutr-ing-row data-ing-index="{idx}">'
                f'<label class="saffron-nutr-bd-main">'
                f'<input type="checkbox" class="saffron-ing-check" data-saffron-nutr-ing-include '
                f'data-ing-index="{idx}" checked aria-label="Include {nm} in nutrition calculation" />'
                f'<span class="saffron-nutr-bd-copy">'
                f'<span class="saffron-nutr-bd-name">{nm}</span>'
                f'<span class="saffron-nutr-bd-match">{food_nm}'
                + (f' <span class="saffron-nutr-bd-badge">{_esc_html(src_short)}</span>' if src_short else "")
                + f'</span></span></label>'
                f'<span class="saffron-comp-input-wrap" title="Weight basis: {w_reason}">'
                f'<input type="text" inputmode="decimal" class="saffron-nutr-input" '
                f'data-saffron-nutr-ing-grams data-ing-index="{idx}" value="{_esc_html(grams_str)}" '
                f'aria-label="Grams for {nm}" />'
                f'<span class="saffron-nutr-unit">g</span>'
                f'</span>'
                f'<span class="saffron-nutr-bd-macros" data-saffron-nutr-ing-macros>{macros_txt}</span>'
                f'</div>'
            )
        else:
            lbl_txt = _esc_html(status_labels.get(status, status or "ignored"))
            prefix = f"{amt} " if amt else ""
            row_html.append(
                f'<div class="saffron-nutr-bd-row is-muted">'
                f'<span class="saffron-nutr-bd-copy">'
                f'<span class="saffron-nutr-bd-name">{prefix}{nm}</span>'
                f'</span>'
                f'<span class="saffron-nutr-bd-badge">{lbl_txt}</span>'
                f'</div>'
            )

    return (
        f'<details class="saffron-nutr-breakdown" data-saffron-nutr-breakdown>'
        f'<summary class="saffron-nutr-bd-summary">'
        f'{_esc_html(i18n_t(lang, "recipe.ingredient_breakdown", matched=matched_n, scalable=scalable_n))}'
        f'</summary>'
        f'<div class="saffron-nutr-bd-head">'
        f'<span class="saffron-nutr-bd-status" data-saffron-nutr-bd-status>{_esc_html(status_text)}</span>'
        f'<button type="button" class="saffron-chip-btn" data-saffron-nutr-ing-reset hidden>{_esc_html(i18n_t(lang, "recipe.reset_ingredients"))}</button>'
        f'</div>'
        f'<div class="saffron-nutr-bd-list">{"".join(row_html)}</div>'
        f'</details>\n'
    )


def html_visit_recipe_nutrition_node(self: Any, node: recipe_nutrition_node) -> None:
    lang = _translator_lang(self, node)
    raw_t = str(node.get("title") or "").strip()
    if not raw_t or raw_t == "Nutrition":
        title = i18n_t(lang, "recipe.nutrition")
    elif raw_t == "Mixed Dish Nutrition":
        title = i18n_t(lang, "recipe.mixed_nutrition")
    else:
        title = raw_t
    raw_per = str(node.get("per") or "").strip()
    per = i18n_t(lang, "recipe.per_serving") if (not raw_per or raw_per == "per serving") else raw_per
    rows = list(node.get("rows") or [])
    profile = node.get("nutrition_profile") or {}
    dec_sep = str(node.get("effective_decimal_sep") or ".")
    per_100g = list(profile.get("nutrients_per_100g") or [])
    per_serving = list(profile.get("nutrients_per_serving") or [])
    total_g = profile.get("total_weight_g")
    serving_g = profile.get("serving_weight_g")
    components = list(profile.get("components") or [])
    is_auto = bool(profile.get("is_auto_calculated"))
    nutr_source = str(profile.get("nutrition_source") or profile.get("auto_nutrition_source") or "")
    ingredient_breakdown = list(profile.get("ingredient_breakdown") or [])

    if _is_epub_translator(self):
        weight_summary = _nutrition_weight_summary(profile, dec_sep)
        self.body.append('<div class="saffron-epub-nutrition">\n')
        self.body.append(f'<h4 class="saffron-epub-group-title">{_esc_html(title)}</h4>\n')
        if weight_summary:
            self.body.append(f'<p class="saffron-epub-nutr-meta">{_esc_html(weight_summary)}</p>\n')
        if is_auto and nutr_source:
            self.body.append(
                f'<p class="saffron-epub-nutr-meta">Auto-calculated from ingredients · {_esc_html(nutr_source)}</p>\n'
            )
        if per_100g:
            serv_map = {str(x["label"]).lower(): x["formatted"] for x in per_serving}
            has_serv = bool(per_serving)
            head_serv = f"<th>{_esc_html(per)}</th>" if has_serv else ""
            self.body.append(
                f'<table><thead><tr><th>Nutrient</th>{head_serv}<th>Per 100 g (mixed)</th></tr></thead><tbody>'
            )
            for item in per_100g:
                lbl = str(item["label"])
                v100 = str(item["formatted"])
                if has_serv:
                    vs = str(serv_map.get(lbl.lower(), ""))
                    self.body.append(
                        f"<tr><th>{_esc_html(lbl)}</th><td>{_esc_html(vs)}</td><td><strong>{_esc_html(v100)}</strong></td></tr>"
                    )
                else:
                    self.body.append(
                        f"<tr><th>{_esc_html(lbl)}</th><td><strong>{_esc_html(v100)}</strong></td></tr>"
                    )
            self.body.append("</tbody></table></div>\n")
        else:
            r_html = "".join(f"<tr><th>{_esc_html(k)}</th><td>{_esc_html(v)}</td></tr>" for k, v in rows)
            self.body.append(f"<table><tbody>{r_html}</tbody></table></div>\n")
        raise nodes.SkipNode

    # Interactive HTML5 Nutrition & Mixed Portion Calculator
    if per_100g and total_g:
        rid = str(node.get("recipe_id") or "recipe")
        rtitle = str(node.get("recipe_title") or "")
        default_eaten = float(serving_g) if (serving_g and float(serving_g) > 0) else 100.0
        default_eaten_str = format_number(default_eaten, decimal_sep=dec_sep)
        total_g_str = format_number(float(total_g), decimal_sep=dec_sep)
        est_badge = "est. " if profile.get("is_estimated") else ""
        weight_label = f"{est_badge}{total_g_str} g mixed"

        # Embed clean JSON payload for client-side mixed-portion calculator & Mix Bowl
        payload = {
            "recipeId": rid,
            "recipeTitle": rtitle,
            "per": per,
            "decimalSep": dec_sep,
            "baseServings": profile.get("base_servings", 1),
            "yieldUnit": profile.get("yield_unit", "servings"),
            "totalWeightG": float(total_g),
            "servingWeightG": float(serving_g) if serving_g else None,
            "isEstimated": bool(profile.get("is_estimated")),
            "isAutoCalculated": is_auto,
            "nutritionSource": nutr_source,
            "coverage": dict(profile.get("coverage") or {}),
            "components": components,
            "ingredientBreakdown": ingredient_breakdown,
            "nutrientsPer100g": per_100g,
            "nutrientsTotal": list(profile.get("nutrients_total") or []),
            "nutrientsPerServing": per_serving,
        }
        payload_json = _json.dumps(payload, ensure_ascii=False).replace("</", r"<\/")
        source_badge_html = (
            f'<span class="saffron-nutr-source" data-saffron-nutr-source '
            f'title="Nutrition source: {_esc_html(nutr_source)}">'
            f'{_esc_html(i18n_t(lang, "recipe.auto_calculated"))} · {_esc_html(nutr_source.split("(", 1)[0].strip() if nutr_source else i18n_t(lang, "recipe.ingredients"))}'
            f'</span>'
            if is_auto
            else ""
        )
        breakdown_html = _render_ingredient_breakdown_html(profile, dec_sep=dec_sep, lang=lang)

        comp_html = ""
        if components:
            comp_rows = []
            for idx, comp in enumerate(components):
                c_name = _esc_html(comp.get("name") or f"Component {idx + 1}")
                c_w = float(comp.get("weight_g") or 0.0)
                c_w_str = format_number(c_w, decimal_sep=dec_sep)
                c_basis = "per 100 g" if comp.get("basis") == "per_100g" else "whole component"
                comp_rows.append(
                    f'<label class="saffron-comp-row">'
                    f'<span class="saffron-comp-name">{c_name} <small>({_esc_html(c_basis)})</small></span>'
                    f'<span class="saffron-comp-input-wrap">'
                    f'<input type="text" inputmode="decimal" class="saffron-nutr-input" '
                    f'data-saffron-comp-weight data-comp-index="{idx}" value="{_esc_html(c_w_str)}" '
                    f'aria-label="Weight in grams for {c_name}" />'
                    f'<span class="saffron-nutr-unit">g</span>'
                    f'</span></label>'
                )
            comp_html = '<div class="saffron-comp-list">' + "".join(comp_rows) + "</div>\n"

        cards = []
        for item in per_100g:
            nkey = str(item.get("key") or "")
            raw_lbl = str(item["label"])
            lbl = i18n_t(lang, f"nutrients.{nkey}", default=raw_lbl) if nkey else raw_lbl
            v100 = str(item["formatted"])
            init_val = float(item["value"]) * (default_eaten / 100.0)
            init_unit = str(item.get("unit") or "")
            init_num = format_number(init_val, decimal_sep=dec_sep)
            init_disp = f"{init_num} {init_unit}".strip()
            cards.append(
                f'<div class="saffron-nutr-item" data-saffron-nutr-card data-nutr-label="{_esc_html(raw_lbl)}">'
                f'<span class="saffron-nutr-val" data-saffron-nutr-val>{_esc_html(init_disp)}</span>'
                f'<span class="saffron-nutr-lbl">{_esc_html(lbl)}</span>'
                f'<span class="saffron-nutr-per100" data-saffron-nutr-per100>{_esc_html(i18n_t(lang, "recipe.per_100g"))}: {_esc_html(v100)}</span>'
                f'</div>'
            )

        serv_btn = ""
        if serving_g and float(serving_g) > 0:
            sg_str = format_number(float(serving_g), decimal_sep=dec_sep)
            serv_btn = (
                f'<button type="button" class="saffron-chip-btn" '
                f'data-saffron-nutr-preset="serving">{_esc_html(i18n_t(lang, "recipe.one_serving", g=sg_str))}</button>'
            )
        pct_val = (default_eaten / float(total_g)) * 100.0
        pct_str = format_number(pct_val, decimal_sep=dec_sep)

        self.body.append(
            f'<div class="saffron-nutrition saffron-nutrition-mixed" data-saffron-nutrition="true" '
            f'data-recipe-id="{_esc_html(rid)}" data-decimal-sep="{_esc_html(dec_sep)}">'
            f'<div class="saffron-nutr-head">'
            f'<h4 class="saffron-subhead">{_esc_html(title)}</h4>'
            f'<div class="saffron-nutr-head-actions">'
            f'{source_badge_html}'
            f'<span class="saffron-nutr-per" data-saffron-nutr-badge>{_esc_html(weight_label)}</span>'
            f'<button type="button" class="saffron-chip-btn saffron-add-mix-btn" data-saffron-add-to-mix>{_esc_html(i18n_t(lang, "recipe.add_mix_bowl"))}</button>'
            f'</div></div>\n'
            f'{comp_html}'
            f'<div class="saffron-nutr-calc" role="region" aria-label="{_esc_html(i18n_t(lang, "recipe.mixed_nutrition"))}">'
            f'<label class="saffron-nutr-field">'
            f'<span>{_esc_html(i18n_t(lang, "recipe.portion_eaten"))}</span>'
            f'<span class="saffron-comp-input-wrap">'
            f'<input type="text" inputmode="decimal" class="saffron-nutr-input" '
            f'data-saffron-nutr-eaten value="{_esc_html(default_eaten_str)}" aria-label="{_esc_html(i18n_t(lang, "recipe.portion_eaten"))}" />'
            f'<span class="saffron-nutr-unit">g</span>'
            f'</span></label>'
            f'<label class="saffron-nutr-field">'
            f'<span>{_esc_html(i18n_t(lang, "recipe.total_mixed_weight"))}</span>'
            f'<span class="saffron-comp-input-wrap">'
            f'<input type="text" inputmode="decimal" class="saffron-nutr-input" '
            f'data-saffron-nutr-total-weight value="{_esc_html(total_g_str)}" aria-label="{_esc_html(i18n_t(lang, "recipe.total_mixed_weight"))}" />'
            f'<span class="saffron-nutr-unit">g</span>'
            f'</span></label>'
            f'<div class="saffron-nutr-presets">'
            f'<button type="button" class="saffron-chip-btn" data-saffron-nutr-preset="100">100 g</button>'
            f'{serv_btn}'
            f'<button type="button" class="saffron-chip-btn" data-saffron-nutr-preset="batch">{_esc_html(i18n_t(lang, "recipe.full_mix"))}</button>'
            f'</div>'
            f'<span class="saffron-nutr-pct" data-saffron-nutr-pct>{_esc_html(i18n_t(lang, "recipe.pct_of", pct=pct_str, total=total_g_str))}</span>'
            f'</div>\n'
            f'<div class="saffron-nutr-grid">{"".join(cards)}</div>'
            f'{breakdown_html}'
            f'<script type="application/json" data-saffron-nutrition-data>{payload_json}</script>'
            f'</div>\n'
        )
        raise nodes.SkipNode

    cards = "".join(
        f'<div class="saffron-nutr-item"><span class="saffron-nutr-val">{_esc_html(v)}</span>'
        f'<span class="saffron-nutr-lbl">{_esc_html(k)}</span></div>'
        for k, v in rows
    )
    self.body.append(
        f'<div class="saffron-nutrition"><div class="saffron-nutr-head">'
        f'<h4 class="saffron-subhead">{_esc_html(title)}</h4>'
        f'<span class="saffron-nutr-per">{_esc_html(per)}</span></div>'
        f'<div class="saffron-nutr-grid">{cards}</div></div>\n'
    )
    raise nodes.SkipNode


def html_depart_recipe_nutrition_node(self: Any, node: recipe_nutrition_node) -> None:
    pass


def html_visit_recipe_note_node(self: Any, node: recipe_note_node) -> None:
    title = str(node.get("title") or "Kitchen Note")
    note_type = str(node.get("note_type") or "tip")
    if _is_epub_translator(self):
        self.body.append(
            f'<div class="saffron-epub-note saffron-epub-note-{_esc_html(note_type)}">'
            f'<p class="saffron-epub-note-title">{_esc_html(title)}</p>\n'
        )
    else:
        self.body.append(
            f'<aside class="saffron-note saffron-note-{_esc_html(note_type)}" role="note">'
            f'<p class="saffron-note-title">{_esc_html(title)}</p>'
            f'<div class="saffron-note-body">\n'
        )


def html_depart_recipe_note_node(self: Any, node: recipe_note_node) -> None:
    if _is_epub_translator(self):
        self.body.append("</div>\n")
    else:
        self.body.append("</div></aside>\n")


def _render_recipe_card_preview_html(rec: dict[str, Any], *, lang: str = "en") -> str:
    alg_labels = get_allergen_labels(lang)
    href = _esc_html(rec.get("href") or f"{rec.get('docname', '')}.html")
    raw_title = str(rec.get("title") or "")
    title = _esc_html(raw_title)
    raw_loc = str(rec.get("localized_name") or "").strip()
    loc_html = (
        f' <span class="saffron-localized-name">({_esc_html(raw_loc)})</span>'
        if raw_loc and fold_text(raw_loc) != fold_text(raw_title)
        else ""
    )
    summary = _esc_html(rec.get("summary") or "")
    courses = _node_courses(rec)
    course_keys = _node_course_keys(rec, courses)
    raw_cat_keys = rec.get("category_keys")
    if isinstance(raw_cat_keys, (list, tuple)) and raw_cat_keys:
        cat_keys = [str(k).strip().lower() for k in raw_cat_keys if str(k).strip()]
    else:
        cat_keys = category_match_keys(course_keys or courses)
    primary_parent, _primary_sub = split_category_path(course_keys[0] if course_keys else (courses[0] if courses else ""))
    course = courses[0] if courses else ""
    course_key = primary_parent.lower() if primary_parent else (course_keys[0] if course_keys else course.lower())
    cuisine = str(rec.get("cuisine") or "")
    total_raw = str(rec.get("total_raw") or "")
    total_min = rec.get("total_min")
    difficulty = str(rec.get("difficulty") or "")
    diff_key = str(rec.get("difficulty_key") or difficulty).lower()
    servings_raw = str(rec.get("servings_raw") or "")
    diets = list(rec.get("diets") or [])
    tags = list(rec.get("tags") or [])
    season = str(rec.get("season") or "")
    season_key = str(rec.get("season_key") or season).lower()
    ing_names = list(rec.get("ingredient_names") or [])
    alt_names = list(rec.get("alternate_names") or [])
    search_terms = list(rec.get("search_terms") or [])
    img_href = str(rec.get("image_href") or "")
    img_alt = _esc_html(rec.get("image_alt") or raw_title)
    rating = rec.get("rating")

    time_badge_html = (
        f'<span class="saffron-card-time">{_esc_html(total_raw)}</span>' if total_raw else ""
    )
    if img_href:
        media_html = (
            f'<div class="saffron-card-media">'
            f'<img class="saffron-card-img no-auto-image-adapt" src="{_esc_html(img_href)}" alt="{img_alt}" loading="lazy" />'
            f"{time_badge_html}"
            f"</div>"
        )
    else:
        monogram = _esc_html((raw_title or "R")[:1].upper())
        media_html = (
            f'<div class="saffron-card-media saffron-card-placeholder" aria-hidden="true">'
            f"<span>{monogram}</span>"
            f"{time_badge_html}"
            f"</div>"
        )

    kicker = " · ".join(_esc_html(p) for p in (*courses, cuisine) if p)
    kicker_html = f'<div class="saffron-card-kicker">{kicker}</div>' if kicker else ""
    summary_html = f'<p class="saffron-card-summary">{summary}</p>' if summary else ""
    rec_allergens = list(rec.get("allergens") or [])
    badges = "".join(
        f'<span class="saffron-pill saffron-pill-diet">{_esc_html(translate_enum_value(lang, "diets", d))}</span>' for d in diets[:3]
    )
    allergen_badge = ""
    if rec_allergens:
        shown_alg = [alg_labels.get(a, ALLERGEN_LABELS.get(a, a)) for a in rec_allergens[:3]]
        alg_text = ", ".join(shown_alg)
        if len(rec_allergens) > 3:
            alg_text = f"{alg_text} +{len(rec_allergens) - 3}"
        allergen_badge = f'<span class="saffron-pill saffron-pill-allergen">{_esc_html(i18n_t(lang, "recipe.contains"))} {_esc_html(alg_text)}</span>'
    all_badges = f"{badges}{allergen_badge}"
    badges_html = f'<div class="saffron-card-badges">{all_badges}</div>' if all_badges else ""
    meta_bits = []
    if servings_raw:
        meta_bits.append(_esc_html(servings_raw))
    if difficulty:
        meta_bits.append(_esc_html(difficulty))
    if rating is not None:
        meta_bits.append(f"★ {float(rating):.1f}")
    nutr_sum = rec.get("nutrition_summary") or {}
    nutr_metrics = compute_nutrition_metrics(nutr_sum)
    ps_m = nutr_metrics["per_serving"]
    p100_m = nutr_metrics["per_100g"]
    pct_m = nutr_metrics["macro_pct"]

    def _fmt_attr_num(val: float | None) -> str:
        if val is None:
            return ""
        if abs(val - round(val)) < 1e-6:
            return str(int(round(val)))
        return f"{val:.1f}"

    kcal_attr = ""
    kcal_srv_int = int(round(ps_m["calories"])) if (ps_m.get("calories") is not None and ps_m["calories"] > 0) else 0
    kcal_100_int = int(round(p100_m["calories"])) if (p100_m.get("calories") is not None and p100_m["calories"] > 0) else 0
    if kcal_srv_int > 0:
        kcal_attr = str(kcal_srv_int)
    if kcal_100_int > 0:
        meta_bits.append(
            f'<span class="saffron-meta-kcal" data-saffron-macro="calories" data-saffron-meta-kcal '
            f'data-kcal-100g="{kcal_100_int}" data-kcal-serving="{kcal_srv_int if kcal_srv_int > 0 else ""}">'
            f'{kcal_100_int} kcal/100g</span>'
        )
    elif kcal_srv_int > 0:
        meta_bits.append(
            f'<span class="saffron-meta-kcal" data-saffron-macro="calories" data-saffron-meta-kcal '
            f'data-kcal-100g="" data-kcal-serving="{kcal_srv_int}">'
            f'{kcal_srv_int} kcal</span>'
        )

    card_has_100g = any(p100_m.get(k) is not None for k in ("protein", "carbs", "fat", "fiber"))
    macro_chips: list[str] = []
    macro_defs = (
        ("protein", i18n_t(lang, "finder.macro_protein_short"), ps_m.get("protein"), p100_m.get("protein"), pct_m.get("protein")),
        ("carbs", i18n_t(lang, "finder.macro_carbs_short"), ps_m.get("carbs"), p100_m.get("carbs"), pct_m.get("carbs")),
        ("fat", i18n_t(lang, "finder.macro_fat_short"), ps_m.get("fat"), p100_m.get("fat"), pct_m.get("fat")),
        ("fiber", i18n_t(lang, "finder.macro_fiber_short"), ps_m.get("fiber"), p100_m.get("fiber"), None),
    )
    for m_key, m_short, m_srv, m_100, m_pct in macro_defs:
        if m_srv is None and m_100 is None:
            continue
        disp_val = m_100 if (card_has_100g and m_100 is not None) else m_srv
        tip_parts = []
        if m_100 is not None:
            tip_parts.append(f"{_fmt_attr_num(m_100)} g/100g")
        if m_pct is not None:
            tip_parts.append(f"{_fmt_attr_num(m_pct)}% kcal")
        if m_srv is not None:
            tip_parts.append(f"{_fmt_attr_num(m_srv)} g/srv")
        tip_attr = _esc_html(" · ".join(tip_parts))
        macro_chips.append(
            f'<span class="saffron-macro-chip" data-saffron-macro="{m_key}" '
            f'data-val-100g="{_fmt_attr_num(m_100)}" data-val-serving="{_fmt_attr_num(m_srv)}" title="{tip_attr}">'
            f'{_esc_html(m_short)} <span data-saffron-macro-val>{_fmt_attr_num(disp_val)}</span>g</span>'
        )
    if macro_chips:
        basis_lbl = "/100g" if card_has_100g else "/srv"
        macros_html = (
            f'<div class="saffron-card-macros" aria-label="{_esc_html(i18n_t(lang, "recipe.nutrition"))}">'
            f'{"".join(macro_chips)}<span class="saffron-macro-basis" data-saffron-macro-basis>{basis_lbl}</span></div>'
        )
    else:
        macros_html = ""

    rid_esc = _esc_html(rec.get("id") or "")
    return (
        f'<article class="saffron-grid-card" data-saffron-card '
        f'data-recipe-id="{rid_esc}" '
        f'data-title="{title}" '
        f'data-localized-name="{_esc_html(raw_loc)}" '
        f'data-alternate-names="{_esc_html("|".join(alt_names))}" '
        f'data-search-terms="{_esc_html(" ".join(search_terms[:160]))}" '
        f'data-course="{_esc_html(course_key)}" '
        f'data-courses="{_esc_html("|".join(cat_keys))}" '
        f'data-cuisine="{_esc_html(cuisine.lower())}" '
        f'data-difficulty="{_esc_html(diff_key)}" '
        f'data-season="{_esc_html(season_key)}" '
        f'data-diets="{_esc_html("|".join(d.lower() for d in diets))}" '
        f'data-allergens="{_esc_html("|".join(a.lower() for a in rec_allergens))}" '
        f'data-tags="{_esc_html("|".join(t.lower() for t in tags))}" '
        f'data-ingredients="{_esc_html("|".join(i.lower() for i in ing_names))}" '
        f'data-calories="{kcal_attr}" '
        f'data-protein="{_fmt_attr_num(ps_m.get("protein"))}" '
        f'data-carbs="{_fmt_attr_num(ps_m.get("carbs"))}" '
        f'data-fat="{_fmt_attr_num(ps_m.get("fat"))}" '
        f'data-fiber="{_fmt_attr_num(ps_m.get("fiber"))}" '
        f'data-kcal-100g="{_fmt_attr_num(p100_m.get("calories"))}" '
        f'data-protein-100g="{_fmt_attr_num(p100_m.get("protein"))}" '
        f'data-carbs-100g="{_fmt_attr_num(p100_m.get("carbs"))}" '
        f'data-fat-100g="{_fmt_attr_num(p100_m.get("fat"))}" '
        f'data-fiber-100g="{_fmt_attr_num(p100_m.get("fiber"))}" '
        f'data-protein-pct="{_fmt_attr_num(pct_m.get("protein"))}" '
        f'data-carbs-pct="{_fmt_attr_num(pct_m.get("carbs"))}" '
        f'data-fat-pct="{_fmt_attr_num(pct_m.get("fat"))}" '
        f'data-fiber-100kcal="{_fmt_attr_num(nutr_metrics.get("fiber_per_100kcal"))}" '
        f'data-nutrition-presets="{_esc_html("|".join(nutr_metrics["presets"]))}" '
        f'data-total-min="{total_min if total_min is not None else ""}" '
        f'data-date="{_esc_html(rec.get("date") or "")}" '
        f'data-rating="{rating if rating is not None else ""}">'
        f'<a class="saffron-grid-card-link" href="{href}">'
        f"{media_html}"
        f'<div class="saffron-card-body">'
        f"{kicker_html}"
        f'<h3 class="saffron-card-title">{title}{loc_html}</h3>'
        f"{summary_html}"
        f"{badges_html}"
        f"{macros_html}"
        f'<div class="saffron-card-meta">{" · ".join(meta_bits)}</div>'
        f"</div></a>"
        f'<button type="button" class="saffron-card-plan-btn" data-saffron-plan-add-card="{rid_esc}" title="{_esc_html(i18n_t(lang, "finder.add_to_plan"))}" aria-label="{_esc_html(i18n_t(lang, "finder.add_to_plan"))}">{_esc_html(i18n_t(lang, "recipe.add_plan"))}</button>'
        f"</article>\n"
    )


def html_visit_recipe_index_node(self: Any, node: recipe_index_node) -> None:
    lang = _translator_lang(self, node)
    alg_labels = get_allergen_labels(lang)
    recipes = list(node.get("resolved_recipes") or [])
    raw_idx_title = str(node.get("title") or "").strip()
    columns = int(node.get("columns") or 3)
    show_filters = bool(node.get("show_filters", True))
    if raw_idx_title == "Explore Recipes":
        title = i18n_t(lang, "finder.explore_recipes")
    elif raw_idx_title:
        title = raw_idx_title
    else:
        title = i18n_t(lang, "finder.explore_recipes") if show_filters else ""

    if _is_epub_translator(self):
        self.body.append('<div class="saffron-epub-index">\n')
        if title:
            self.body.append(f'<h2 class="saffron-epub-section-title">{_esc_html(title)}</h2>\n')
        by_course: dict[str, list[dict[str, Any]]] = {}
        for rec in recipes:
            c = str(rec.get("course") or i18n_t(lang, "nav.recipes"))
            by_course.setdefault(c, []).append(rec)
        for c_name, c_items in by_course.items():
            self.body.append(f"<h3>{_esc_html(c_name)}</h3>\n<ul>\n")
            for rec in c_items:
                href = _esc_html(rec.get("href") or "")
                rtitle = _esc_html(rec.get("title") or "")
                meta = " · ".join(
                    p for p in (str(rec.get("total_raw") or ""), str(rec.get("servings_raw") or "")) if p
                )
                meta_html = f" — {_esc_html(meta)}" if meta else ""
                self.body.append(f'<li><a href="{href}">{rtitle}</a>{meta_html}</li>\n')
            self.body.append("</ul>\n")
        self.body.append("</div>\n")
        raise nodes.SkipNode

    # Interactive HTML5 Food-Blog Recipe Finder
    parent_order = {lbl.lower(): idx for idx, (_sl, lbl, _subs) in enumerate(CANONICAL_CATEGORY_TREE)}
    sub_order: dict[str, dict[str, int]] = {
        lbl.lower(): {sub.lower(): sidx for sidx, sub in enumerate(subs)}
        for _sl, lbl, subs in CANONICAL_CATEGORY_TREE
    }
    tree_groups: dict[str, dict[str, Any]] = {}
    for r in recipes:
        rc = _node_courses(r)
        rks = _node_course_keys(r, rc)
        for idx, k in enumerate(rks):
            p_key, s_key = split_category_path(k)
            lbl_raw = rc[idx] if idx < len(rc) else k.title()
            p_lbl_raw, s_lbl_raw = split_category_path(lbl_raw)
            pk = p_key.lower()
            if not pk:
                continue
            p_lbl = p_lbl_raw or translate_enum_value(lang, "courses", p_key)
            grp = tree_groups.setdefault(pk, {"label": p_lbl, "subs": {}})
            if s_key:
                sk = s_key.lower()
                s_lbl = s_lbl_raw or translate_enum_value(lang, "subcategories", s_key)
                grp["subs"].setdefault(sk, s_lbl)

    def _build_course_opts() -> str:
        parts: list[str] = []
        ordered_pks = sorted(
            tree_groups.keys(),
            key=lambda pk: (parent_order.get(pk, 999), tree_groups[pk]["label"].lower(), pk),
        )
        for pk in ordered_pks:
            grp = tree_groups[pk]
            p_lbl = grp["label"]
            subs_map = grp["subs"]
            if subs_map:
                all_in = i18n_t(lang, "finder.all_in_category", label=p_lbl)
                sub_ord = sub_order.get(pk, {})
                sub_items = sorted(
                    subs_map.items(),
                    key=lambda kv: (sub_ord.get(kv[0], 999), kv[1].lower(), kv[0]),
                )
                sub_opts = "".join(
                    f'<option value="{_esc_html(f"{pk} / {sk}")}">{_esc_html(sl)}</option>'
                    for sk, sl in sub_items
                )
                parts.append(
                    f'<optgroup label="{_esc_html(p_lbl)}">'
                    f'<option value="{_esc_html(pk)}">{_esc_html(all_in)}</option>'
                    f"{sub_opts}</optgroup>"
                )
            else:
                parts.append(f'<option value="{_esc_html(pk)}">{_esc_html(p_lbl)}</option>')
        return "".join(parts)

    cuisines = sorted({str(r.get("cuisine")) for r in recipes if r.get("cuisine")})
    diets = sorted({d for r in recipes for d in (r.get("diets") or [])})
    diff_pairs = sorted({(str(r.get("difficulty_key") or r.get("difficulty") or "").lower(), str(r.get("difficulty") or "")) for r in recipes if r.get("difficulty")})
    season_pairs = sorted({(str(r.get("season_key") or r.get("season") or "").lower(), str(r.get("season") or "")) for r in recipes if r.get("season")})

    # Popular ingredients for quick pantry filter chips
    ing_counts: dict[str, int] = {}
    for rec in recipes:
        for nm in {n.lower().strip() for n in (rec.get("ingredient_names") or []) if n}:
            ing_counts[nm] = ing_counts.get(nm, 0) + 1
    top_ings = [k for k, v in sorted(ing_counts.items(), key=lambda kv: (-kv[1], kv[0])) if v >= 2][:8]

    self.body.append(
        f'<section class="saffron-finder" data-saffron-finder="true" data-columns="{columns}">\n'
    )
    if title:
        self.body.append(f'<h2 class="saffron-finder-title">{_esc_html(title)}</h2>\n')

    if show_filters:
        course_opts = _build_course_opts()
        cuisine_opts = "".join(f'<option value="{_esc_html(c.lower())}">{_esc_html(c)}</option>' for c in cuisines)
        diff_opts = "".join(f'<option value="{_esc_html(k)}">{_esc_html(lbl)}</option>' for k, lbl in diff_pairs)
        season_opts = "".join(f'<option value="{_esc_html(k)}">{_esc_html(lbl)}</option>' for k, lbl in season_pairs)
        diet_pills = "".join(
            f'<button type="button" class="saffron-filter-pill" data-saffron-filter-diet="{_esc_html(d.lower())}" aria-pressed="false">{_esc_html(translate_enum_value(lang, "diets", d))}</button>'
            for d in diets
        )
        ing_chips = "".join(
            f'<button type="button" class="saffron-pantry-chip" data-saffron-pantry-chip="{_esc_html(nm)}">{_esc_html(nm)}</button>'
            for nm in top_ings
        )
        avoid_pills = "".join(
            f'<button type="button" class="saffron-filter-pill saffron-avoid-pill" '
            f'data-saffron-avoid-allergen="{_esc_html(item["key"])}" aria-pressed="false">'
            f'{_esc_html(i18n_t(lang, "finder.no_allergen", label=alg_labels.get(item["key"], item["label"])))}</button>'
            for item in ALLERGEN_CATALOG
        )
        nutr_pills = "".join(
            f'<button type="button" class="saffron-filter-pill saffron-nutr-pill" '
            f'data-saffron-filter-nutrition="{_esc_html(p["key"])}" aria-pressed="false" '
            f'title="{_esc_html(i18n_t(lang, p["tip_key"]))}">'
            f'{_esc_html(i18n_t(lang, p["label_key"]))}</button>'
            for p in NUTRITION_PRESETS
        )
        sort_opts_html = (
            f'<optgroup label="{_esc_html(i18n_t(lang, "finder.sort_group_general"))}">'
            f'<option value="default">{_esc_html(i18n_t(lang, "finder.sort_default"))}</option>'
            f'<option value="time">{_esc_html(i18n_t(lang, "finder.sort_time"))}</option>'
            f'<option value="title">{_esc_html(i18n_t(lang, "finder.sort_title"))}</option>'
            f'<option value="date">{_esc_html(i18n_t(lang, "finder.sort_date"))}</option>'
            f'<option value="rating">{_esc_html(i18n_t(lang, "finder.sort_rating"))}</option>'
            '</optgroup>'
            f'<optgroup label="{_esc_html(i18n_t(lang, "finder.sort_group_nutrition"))}">'
            f'<option value="protein_desc">{_esc_html(i18n_t(lang, "finder.sort_protein_desc"))}</option>'
            f'<option value="protein_asc">{_esc_html(i18n_t(lang, "finder.sort_protein_asc"))}</option>'
            f'<option value="carbs_asc">{_esc_html(i18n_t(lang, "finder.sort_carbs_asc"))}</option>'
            f'<option value="carbs_desc">{_esc_html(i18n_t(lang, "finder.sort_carbs_desc"))}</option>'
            f'<option value="calories_asc">{_esc_html(i18n_t(lang, "finder.sort_calories_asc"))}</option>'
            f'<option value="calories_desc">{_esc_html(i18n_t(lang, "finder.sort_calories_desc"))}</option>'
            f'<option value="fat_asc">{_esc_html(i18n_t(lang, "finder.sort_fat_asc"))}</option>'
            f'<option value="fat_desc">{_esc_html(i18n_t(lang, "finder.sort_fat_desc"))}</option>'
            f'<option value="fiber_desc">{_esc_html(i18n_t(lang, "finder.sort_fiber_desc"))}</option>'
            '</optgroup>'
        )
        nutr_custom_html = (
            '  <details class="saffron-finder-nutr-custom" data-saffron-nutr-details>\n'
            f'    <summary>{_esc_html(i18n_t(lang, "finder.nutr_custom_toggle"))}</summary>\n'
            '    <div class="saffron-nutr-custom-grid">\n'
            '      <label class="saffron-nutr-field">'
            f'<span>{_esc_html(i18n_t(lang, "finder.nutr_basis"))}</span>'
            '<select class="saffron-finder-select" data-saffron-nutr-basis>'
            f'<option value="100g" selected>{_esc_html(i18n_t(lang, "finder.nutr_basis_100g"))}</option>'
            f'<option value="serving">{_esc_html(i18n_t(lang, "finder.nutr_basis_serving"))}</option>'
            '</select></label>\n'
            '      <label class="saffron-nutr-field">'
            f'<span>{_esc_html(i18n_t(lang, "finder.nutr_min_protein"))}</span>'
            '<input type="number" min="0" step="any" class="saffron-finder-input" data-saffron-min-protein data-unit="g" placeholder="g / 100 g" /></label>\n'
            '      <label class="saffron-nutr-field">'
            f'<span>{_esc_html(i18n_t(lang, "finder.nutr_max_carbs"))}</span>'
            '<input type="number" min="0" step="any" class="saffron-finder-input" data-saffron-max-carbs data-unit="g" placeholder="g / 100 g" /></label>\n'
            '      <label class="saffron-nutr-field">'
            f'<span>{_esc_html(i18n_t(lang, "finder.nutr_min_carbs"))}</span>'
            '<input type="number" min="0" step="any" class="saffron-finder-input" data-saffron-min-carbs data-unit="g" placeholder="g / 100 g" /></label>\n'
            '      <label class="saffron-nutr-field">'
            f'<span>{_esc_html(i18n_t(lang, "finder.nutr_max_calories"))}</span>'
            '<input type="number" min="0" step="any" class="saffron-finder-input" data-saffron-max-calories data-unit="kcal" placeholder="kcal / 100 g" /></label>\n'
            '      <label class="saffron-nutr-field">'
            f'<span>{_esc_html(i18n_t(lang, "finder.nutr_max_fat"))}</span>'
            '<input type="number" min="0" step="any" class="saffron-finder-input" data-saffron-max-fat data-unit="g" placeholder="g / 100 g" /></label>\n'
            '      <label class="saffron-nutr-field">'
            f'<span>{_esc_html(i18n_t(lang, "finder.nutr_min_fiber"))}</span>'
            '<input type="number" min="0" step="any" class="saffron-finder-input" data-saffron-min-fiber data-unit="g" placeholder="g / 100 g" /></label>\n'
            '    </div>\n'
            '  </details>\n'
        )
        self.body.append(
            '<div class="saffron-finder-panel">\n'
            '  <div class="saffron-finder-search-row">\n'
            '    <div class="saffron-finder-input-wrap">\n'
            f'      <label class="doxtr-sr-only" for="saffron-finder-q">{_esc_html(i18n_t(lang, "nav.open_search"))}</label>\n'
            f'      <input id="saffron-finder-q" type="search" class="saffron-finder-input" data-saffron-finder-q placeholder="{_esc_html(i18n_t(lang, "finder.search_placeholder"))}" autocomplete="off" />\n'
            '    </div>\n'
            '    <div class="saffron-finder-input-wrap">\n'
            f'      <label class="doxtr-sr-only" for="saffron-finder-ing">{_esc_html(i18n_t(lang, "finder.ingredient_placeholder"))}</label>\n'
            f'      <input id="saffron-finder-ing" type="search" class="saffron-finder-input" data-saffron-finder-ing placeholder="{_esc_html(i18n_t(lang, "finder.ingredient_placeholder"))}" autocomplete="off" />\n'
            '    </div>\n'
            '    <div class="saffron-finder-input-wrap">\n'
            f'      <label class="doxtr-sr-only" for="saffron-finder-exclude">{_esc_html(i18n_t(lang, "finder.exclude_placeholder"))}</label>\n'
            f'      <input id="saffron-finder-exclude" type="search" class="saffron-finder-input" data-saffron-finder-exclude placeholder="{_esc_html(i18n_t(lang, "finder.exclude_placeholder"))}" autocomplete="off" />\n'
            '    </div>\n'
            '  </div>\n'
            '  <div class="saffron-finder-selects">\n'
            f'    <select class="saffron-finder-select" data-saffron-filter-course aria-label="{_esc_html(i18n_t(lang, "finder.all_courses"))}"><option value="">{_esc_html(i18n_t(lang, "finder.all_courses"))}</option>{course_opts}</select>\n'
            f'    <select class="saffron-finder-select" data-saffron-filter-time aria-label="{_esc_html(i18n_t(lang, "finder.any_time"))}">'
            f'<option value="">{_esc_html(i18n_t(lang, "finder.any_time"))}</option><option value="30">{_esc_html(i18n_t(lang, "finder.le_30"))}</option><option value="60">{_esc_html(i18n_t(lang, "finder.le_60"))}</option><option value="slow">{_esc_html(i18n_t(lang, "finder.slow_gt_60"))}</option>'
            '</select>\n'
            f'    <select class="saffron-finder-select" data-saffron-filter-difficulty aria-label="{_esc_html(i18n_t(lang, "finder.any_level"))}"><option value="">{_esc_html(i18n_t(lang, "finder.any_level"))}</option>{diff_opts}</select>\n'
            f'    <select class="saffron-finder-select" data-saffron-filter-cuisine aria-label="{_esc_html(i18n_t(lang, "finder.all_cuisines"))}"><option value="">{_esc_html(i18n_t(lang, "finder.all_cuisines"))}</option>{cuisine_opts}</select>\n'
            f'    <select class="saffron-finder-select" data-saffron-filter-season aria-label="{_esc_html(i18n_t(lang, "finder.all_seasons"))}"><option value="">{_esc_html(i18n_t(lang, "finder.all_seasons"))}</option>{season_opts}</select>\n'
            f'    <select class="saffron-finder-select" data-saffron-finder-sort aria-label="Sort recipes">{sort_opts_html}</select>\n'
            '  </div>\n'
            + (f'  <div class="saffron-finder-diets" role="group" aria-label="Diet"><span class="saffron-finder-row-label">{_esc_html(i18n_t(lang, "finder.diet"))}</span>{diet_pills}</div>\n' if diet_pills else "")
            + f'  <div class="saffron-finder-nutrition" role="group" aria-label="{_esc_html(i18n_t(lang, "finder.nutrition"))}"><span class="saffron-finder-row-label">{_esc_html(i18n_t(lang, "finder.nutrition"))}</span>{nutr_pills}</div>\n'
            + nutr_custom_html
            + f'  <div class="saffron-finder-avoid" role="group" aria-label="Avoid"><span class="saffron-finder-row-label">{_esc_html(i18n_t(lang, "finder.avoid"))}</span>{avoid_pills}</div>\n'
            + (f'  <div class="saffron-finder-pantry" role="group" aria-label="Pantry"><span class="saffron-finder-row-label">{_esc_html(i18n_t(lang, "finder.pantry"))}</span>{ing_chips}</div>\n' if ing_chips else "")
            + '  <div class="saffron-finder-footer">\n'
            f'    <span class="saffron-finder-count" data-saffron-finder-count role="status">{_esc_html(i18n_t(lang, "finder.showing_count", shown=len(recipes), total=len(recipes)))}</span>\n'
            '    <span class="saffron-finder-excl-status" data-saffron-finder-excl-status hidden></span>\n'
            '    <div class="saffron-finder-footer-actions">\n'
            f'      <button type="button" class="saffron-chip-btn" data-saffron-open-meal-plan>{_esc_html(i18n_t(lang, "finder.meal_plan"))}</button>\n'
            f'      <button type="button" class="saffron-reset-btn" data-saffron-finder-reset hidden>{_esc_html(i18n_t(lang, "finder.clear_filters"))}</button>\n'
            '    </div>\n'
            '  </div>\n'
            '</div>\n'
        )

    filter_course_low = str(node.get("filter_course") or "").strip().lower()
    group_by_sub = bool(node.get("group_by_subcategory", False))
    if group_by_sub and filter_course_low and "/" not in filter_course_low:
        target_parent, _ = split_category_path(filter_course_low)
        tp_low = target_parent.lower()
        sub_ord = sub_order.get(tp_low, {})
        sub_buckets: dict[str, tuple[str, list[dict[str, Any]]]] = {}
        ungrouped: list[dict[str, Any]] = []
        for rec in recipes:
            rc = _node_courses(rec)
            rks = _node_course_keys(rec, rc)
            matched_subs: list[tuple[str, str]] = []
            for idx, k in enumerate(rks):
                pk, sk = split_category_path(k)
                if pk.lower() == tp_low and sk:
                    lbl_raw = rc[idx] if idx < len(rc) else ""
                    _pl, sl_raw = split_category_path(lbl_raw)
                    s_lbl = sl_raw or translate_enum_value(lang, "subcategories", sk)
                    pair = (sk.lower(), s_lbl)
                    if pair not in matched_subs:
                        matched_subs.append(pair)
            if matched_subs:
                for sk_low, s_lbl in matched_subs:
                    bucket = sub_buckets.setdefault(sk_low, (s_lbl, []))
                    if rec not in bucket[1]:
                        bucket[1].append(rec)
            else:
                ungrouped.append(rec)

        if sub_buckets:
            ordered_subs = sorted(
                sub_buckets.items(),
                key=lambda kv: (sub_ord.get(kv[0], 999), kv[1][0].lower(), kv[0]),
            )
            all_lbl = i18n_t(lang, "finder.all_subcategories")
            pills = [
                f'<button type="button" class="saffron-subcat-pill is-active" data-saffron-subcat-pill="all" aria-pressed="true">'
                f'{_esc_html(all_lbl)} <span class="saffron-subcat-count">{len(recipes)}</span></button>'
            ]
            for sk_low, (s_lbl, items) in ordered_subs:
                pills.append(
                    f'<button type="button" class="saffron-subcat-pill" data-saffron-subcat-pill="{_esc_html(sk_low)}" aria-pressed="false">'
                    f'{_esc_html(s_lbl)} <span class="saffron-subcat-count">{len(items)}</span></button>'
                )
            self.body.append(
                f'<div class="saffron-subcat-bar" data-saffron-subcat-bar role="group" aria-label="{_esc_html(translate_enum_value(lang, "courses", target_parent))}">'
                + "".join(pills)
                + "</div>\n"
            )
            for sk_low, (s_lbl, items) in ordered_subs:
                self.body.append(
                    f'<section class="saffron-subcat-section" data-saffron-subcat-section="{_esc_html(sk_low)}">\n'
                    f'<h2 class="saffron-subcat-heading">{_esc_html(s_lbl)} '
                    f'<span class="saffron-subcat-count">{len(items)}</span></h2>\n'
                    f'<div class="saffron-card-grid saffron-cols-{columns}" data-saffron-card-grid>\n'
                )
                for rec in items:
                    self.body.append(_render_recipe_card_preview_html(rec, lang=lang))
                self.body.append("</div>\n</section>\n")
            if ungrouped:
                self.body.append(
                    f'<section class="saffron-subcat-section" data-saffron-subcat-section="other">\n'
                    f'<div class="saffron-card-grid saffron-cols-{columns}" data-saffron-card-grid>\n'
                )
                for rec in ungrouped:
                    self.body.append(_render_recipe_card_preview_html(rec, lang=lang))
                self.body.append("</div>\n</section>\n")
            self.body.append("</section>\n")
            raise nodes.SkipNode

    self.body.append(f'<div class="saffron-card-grid saffron-cols-{columns}" data-saffron-card-grid>\n')
    for rec in recipes:
        self.body.append(_render_recipe_card_preview_html(rec, lang=lang))
    self.body.append("</div>\n")
    self.body.append(
        '<p class="saffron-finder-empty" data-saffron-finder-empty hidden>'
        f'{_esc_html(i18n_t(lang, "finder.empty_state"))}'
        "</p>\n"
    )
    self.body.append("</section>\n")
    raise nodes.SkipNode


def html_depart_recipe_index_node(self: Any, node: recipe_index_node) -> None:
    pass


def html_visit_recipe_qty_node(self: Any, node: recipe_qty_node) -> None:
    raw = str(node.get("raw") or node.astext())
    if _is_epub_translator(self):
        self.body.append(f'<strong class="saffron-epub-qty">{_esc_html(raw)}</strong>')
        raise nodes.SkipNode
    if node.get("scalable") and node.get("value") is not None:
        base_val = float(node["value"])
        max_val = node.get("max_value")
        unit = str(node.get("unit") or "")
        dim = str(node.get("dimension") or "")
        dec_s = str(node.get("decimal_style") or ".")
        max_attr = f' data-base-max="{float(max_val):g}"' if max_val is not None else ""
        self.body.append(
            f'<span class="saffron-inline-qty" data-saffron-inline-qty '
            f'data-base-qty="{base_val:g}"{max_attr} '
            f'data-base-unit="{_esc_html(unit)}" '
            f'data-dimension="{_esc_html(dim)}" '
            f'data-decimal-style="{_esc_html(dec_s)}">{_esc_html(raw)}</span>'
        )
    else:
        self.body.append(f'<span class="saffron-inline-qty">{_esc_html(raw)}</span>')
    raise nodes.SkipNode


def html_depart_recipe_qty_node(self: Any, node: recipe_qty_node) -> None:
    pass


def html_visit_recipe_timer_node(self: Any, node: recipe_timer_node) -> None:
    raw = str(node.get("raw") or node.astext())
    secs = int(node.get("seconds") or 60)
    lbl = _format_timer_label(raw, secs)
    if _is_epub_translator(self):
        self.body.append(f'<span class="saffron-epub-timer">{_esc_html(lbl)}</span>')
        raise nodes.SkipNode
    rid = str(node.get("recipe_id") or "recipe")
    rtitle = str(node.get("recipe_title") or "")
    pidx = node.get("pill_index")
    timer_key = f"{rid}::{pidx}" if pidx is not None else f"{rid}::{lbl}"
    self.body.append(
        f'<button type="button" class="saffron-timer-pill" '
        f'data-saffron-timer-seconds="{secs}" '
        f'data-saffron-timer-key="{_esc_html(timer_key)}" '
        f'data-recipe-id="{_esc_html(rid)}" '
        f'data-recipe-title="{_esc_html(rtitle)}" '
        f'data-timer-label="{_esc_html(lbl)}" '
        f'title="Click to start/pause {secs // 60} min timer (persists across pages)">'
        f'<span class="saffron-timer-icon" aria-hidden="true">⏱</span> '
        f'<span class="saffron-timer-text">{_esc_html(lbl)}</span>'
        f"</button>"
    )
    raise nodes.SkipNode


def html_depart_recipe_timer_node(self: Any, node: recipe_timer_node) -> None:
    pass


# ---------------------------------------------------------------------------
# LaTeX / LuaLaTeX PDF Visitors
# ---------------------------------------------------------------------------
def _resolve_latex_hero_filename(translator: Any, node: recipe_card_node) -> str:
    hero_img = next(
        (img for h in node.findall(recipe_hero_node) for img in h.findall(nodes.image)),
        None,
    )
    if hero_img is None:
        return ""
    raw_uri = str(hero_img.get("uri") or "").strip()
    if not raw_uri:
        return ""
    builder_images = getattr(getattr(translator, "builder", None), "images", None) or {}
    mapped = str(builder_images.get(raw_uri, raw_uri) or "").strip()
    if not mapped or "://" in mapped:
        return ""
    p = Path(mapped)
    if "." in p.stem:
        return f"{{{p.with_suffix('').as_posix()}}}{p.suffix}"
    return p.as_posix()


def latex_visit_recipe_card_node(self: Any, node: recipe_card_node) -> None:
    lang = _translator_lang(self, node)
    title_raw = str(node.get("title") or "")
    localized_raw = str(node.get("localized_name") or "").strip()
    show_loc_name = bool(localized_raw and fold_text(localized_raw) != fold_text(title_raw))
    title = _esc_latex(title_raw)
    subtitle = _esc_latex(node.get("subtitle") or "")
    summary = _esc_latex(node.get("summary") or "")
    courses = _node_courses(node)
    kicker = _esc_latex(" · ".join(p for p in (*courses, node.get("cuisine") or "", node.get("season") or "") if p))
    rid = re.sub(r"[^a-zA-Z0-9_-]", "-", str(node.get("recipe_id") or "recipe"))
    hero_file = _resolve_latex_hero_filename(self, node)
    self.body.append(f"\n\\begin{{saffronRecipeCard}}{{{title}}}{{{kicker}}}\n")
    self.body.append(f"\\label{{recipe:{rid}}}\n")
    if hero_file:
        self.body.append(f"\\saffronRecipeHeroImage{{{hero_file}}}\n")
    if show_loc_name:
        self.body.append(f"\\saffronRecipeLocalizedName{{{_esc_latex(localized_raw)}}}\n")
    if subtitle:
        self.body.append(f"\\saffronRecipeSubtitle{{{subtitle}}}\n")
    self.body.append("\\saffronRenderRecipeHero\n")

    meta_pairs: list[str] = []
    if node.get("servings_raw"):
        meta_pairs.append(f"\\saffronMetaItem{{{_esc_latex(i18n_t(lang, 'recipe.yield'))}}}{{{_esc_latex(node['servings_raw'])}}}")
    if node.get("prep_raw"):
        meta_pairs.append(f"\\saffronMetaItem{{{_esc_latex(i18n_t(lang, 'recipe.prep'))}}}{{{_esc_latex(node['prep_raw'])}}}")
    if node.get("cook_raw"):
        meta_pairs.append(f"\\saffronMetaItem{{{_esc_latex(i18n_t(lang, 'recipe.cook'))}}}{{{_esc_latex(node['cook_raw'])}}}")
    if node.get("total_raw"):
        meta_pairs.append(f"\\saffronMetaItem{{{_esc_latex(i18n_t(lang, 'recipe.total'))}}}{{{_esc_latex(node['total_raw'])}}}")
    if node.get("difficulty"):
        diff_lbl = translate_enum_value(lang, "difficulties", str(node["difficulty"]))
        meta_pairs.append(f"\\saffronMetaItem{{{_esc_latex(i18n_t(lang, 'recipe.level'))}}}{{{_esc_latex(diff_lbl)}}}")
    temp = node.get("temp")
    if temp:
        meta_pairs.append(f"\\saffronMetaItem{{{_esc_latex(i18n_t(lang, 'recipe.oven'))}}}{{{temp['c']}\\textdegree C / {temp['f']}\\textdegree F}}")
    if meta_pairs:
        self.body.append("\\saffronRecipeMeta{" + " ".join(meta_pairs) + "}\n")

    diets = list(node.get("diets") or [])
    if diets:
        self.body.append(
            "\\saffronRecipeBadges{"
            + " ".join(f"\\saffronBadge{{{_esc_latex(translate_enum_value(lang, 'diets', d))}}}" for d in diets)
            + "}\n"
        )
    if summary:
        self.body.append(f"\\saffronRecipeSummary{{{summary}}}\n")


def latex_depart_recipe_card_node(self: Any, node: recipe_card_node) -> None:
    schema_url = str(node.get("schema_url") or "https://schema.org/Recipe")
    self.body.append(f"\\saffronSchemaRef{{{schema_url}}}\n")
    self.body.append("\\end{saffronRecipeCard}\n")


def latex_visit_recipe_hero_node(self: Any, node: recipe_hero_node) -> None:
    raise nodes.SkipNode


def latex_depart_recipe_hero_node(self: Any, node: recipe_hero_node) -> None:
    pass


def latex_visit_recipe_gallery_node(self: Any, node: recipe_gallery_node) -> None:
    self.body.append("\n\\begin{saffronGallery}\n")


def latex_depart_recipe_gallery_node(self: Any, node: recipe_gallery_node) -> None:
    self.body.append("\\end{saffronGallery}\n")


def latex_visit_recipe_pdf_spread_node(self: Any, node: recipe_pdf_spread_node) -> None:
    self.body.append("\n\\begin{saffronRecipeSpread}\n")


def latex_depart_recipe_pdf_spread_node(self: Any, node: recipe_pdf_spread_node) -> None:
    self.body.append("\\end{saffronRecipeSpread}\n")


def latex_visit_recipe_pdf_col_break_node(self: Any, node: recipe_pdf_col_break_node) -> None:
    self.body.append("\\saffronSpreadSwitch\n")
    raise nodes.SkipNode


def latex_depart_recipe_pdf_col_break_node(self: Any, node: recipe_pdf_col_break_node) -> None:
    pass


def latex_visit_recipe_latex_hook_node(self: Any, node: recipe_latex_hook_node) -> None:
    raw = str(node.get("latex") or "")
    if raw:
        self.body.append(raw)
    raise nodes.SkipNode


def latex_depart_recipe_latex_hook_node(self: Any, node: recipe_latex_hook_node) -> None:
    pass


def latex_visit_recipe_ingredients_node(self: Any, node: recipe_ingredients_node) -> None:
    lang = _translator_lang(self, node)
    items = list(node.get("items") or [])
    block_title = str(node.get("group") or "")
    ing_heading = _esc_latex(i18n_t(lang, "recipe.ingredients"))
    self.body.append(f"\n\\begin{{saffronIngredientsBox}}{{{ing_heading}}}\n")
    last_group = None
    for ing in items:
        grp = str(ing.get("group") or block_title or "")
        if grp and grp != last_group:
            self.body.append(f"\\saffronIngredientGroup{{{_esc_latex(grp)}}}\n")
            last_group = grp
        amt = _esc_latex(ing.get("amount_raw") or "")
        name = _esc_latex(ing.get("name") or "")
        note = _esc_latex(ing.get("note") or "")
        self.body.append(f"\\saffronIngredientRow{{{amt}}}{{{name}}}{{{note}}}\n")
    self.body.append("\\end{saffronIngredientsBox}\n")
    raise nodes.SkipNode


def latex_depart_recipe_ingredients_node(self: Any, node: recipe_ingredients_node) -> None:
    pass


def latex_visit_recipe_steps_node(self: Any, node: recipe_steps_node) -> None:
    lang = _translator_lang(self, node)
    raw_t = str(node.get("title") or "").strip()
    title = _esc_latex(raw_t if (raw_t and raw_t != "Instructions") else i18n_t(lang, "recipe.instructions"))
    self.body.append(f"\n\\begin{{saffronSteps}}{{{title}}}\n")


def latex_depart_recipe_steps_node(self: Any, node: recipe_steps_node) -> None:
    self.body.append("\\end{saffronSteps}\n")


def latex_visit_recipe_step_node(self: Any, node: recipe_step_node) -> None:
    num = int(node.get("number") or 1)
    self.body.append(f"\\saffronStep{{{num}}}{{")


def latex_depart_recipe_step_node(self: Any, node: recipe_step_node) -> None:
    self.body.append("}\n")


def latex_visit_recipe_equipment_node(self: Any, node: recipe_equipment_node) -> None:
    lang = _translator_lang(self, node)
    raw_t = str(node.get("title") or "").strip()
    title = _esc_latex(raw_t if (raw_t and raw_t != "Equipment") else i18n_t(lang, "recipe.equipment"))
    items = ", ".join(_esc_latex(it) for it in node.get("items") or [])
    self.body.append(f"\n\\saffronEquipmentList{{{title}}}{{{items}}}\n")
    raise nodes.SkipNode


def latex_depart_recipe_equipment_node(self: Any, node: recipe_equipment_node) -> None:
    pass


def latex_visit_recipe_nutrition_node(self: Any, node: recipe_nutrition_node) -> None:
    lang = _translator_lang(self, node)
    raw_t = str(node.get("title") or "").strip()
    title = _esc_latex(raw_t if (raw_t and raw_t != "Nutrition") else i18n_t(lang, "recipe.nutrition"))
    raw_per = str(node.get("per") or "").strip()
    per = raw_per if (raw_per and raw_per != "per serving") else i18n_t(lang, "recipe.per_serving")
    profile = node.get("nutrition_profile") or {}
    dec_sep = str(node.get("effective_decimal_sep") or ".")
    per_100g = list(profile.get("nutrients_per_100g") or [])
    per_serving = list(profile.get("nutrients_per_serving") or [])

    if per_100g:
        ws_plain = _nutrition_weight_summary(profile, dec_sep)
        if profile.get("is_auto_calculated") and profile.get("nutrition_source"):
            src_txt = f"{i18n_t(lang, 'pdf.auto_calculated_from')} · {profile['nutrition_source']}"
            ws_plain = f"{ws_plain} · {src_txt}" if ws_plain else src_txt
        weight_summary = _esc_latex(ws_plain)
        cells_100 = " \\textbar{} ".join(
            f"\\textbf{{{_esc_latex(it['label'])}:}} {_esc_latex(it['formatted'])}"
            for it in per_100g
        )
        cells_serv = ""
        if per_serving:
            s_pairs = " \\textbar{} ".join(
                f"\\textbf{{{_esc_latex(it['label'])}:}} {_esc_latex(it['formatted'])}"
                for it in per_serving
            )
            cells_serv = f"\\textbf{{{_esc_latex(per)}:}} {s_pairs}"
        self.body.append(
            f"\n\\saffronNutritionMixed{{{title}}}{{{weight_summary}}}{{{cells_serv}}}{{{cells_100}}}\n"
        )
        raise nodes.SkipNode

    cells = " \\textbar{} ".join(
        f"\\textbf{{{_esc_latex(k)}:}} {_esc_latex(v)}" for k, v in node.get("rows") or []
    )
    self.body.append(f"\n\\saffronNutritionStrip{{{title} ({_esc_latex(per)})}}{{{cells}}}\n")
    raise nodes.SkipNode


def latex_depart_recipe_nutrition_node(self: Any, node: recipe_nutrition_node) -> None:
    pass


def latex_visit_recipe_note_node(self: Any, node: recipe_note_node) -> None:
    lang = _translator_lang(self, node)
    ntype = str(node.get("note_type") or "").strip().lower()
    raw_t = str(node.get("title") or "").strip()
    if raw_t and raw_t not in {"Kitchen Note", "Chef's Tip", "Serving & Pairing", "Serving", "Storage", "Ingredient Swap", "Make Ahead", "Baker's Note"}:
        title = _esc_latex(raw_t)
    else:
        title = _esc_latex(i18n_t(lang, f"notes.{ntype}", default=i18n_t(lang, "notes.default")))
    self.body.append(f"\n\\begin{{saffronNote}}{{{title}}}\n")


def latex_depart_recipe_note_node(self: Any, node: recipe_note_node) -> None:
    self.body.append("\\end{saffronNote}\n")


def latex_visit_recipe_index_node(self: Any, node: recipe_index_node) -> None:
    lang = _translator_lang(self, node)
    recipes = list(node.get("resolved_recipes") or [])
    raw_t = str(node.get("title") or "").strip()
    title = _esc_latex(raw_t if (raw_t and raw_t not in {"Recipe Directory", "Explore Recipes"}) else i18n_t(lang, "pdf.directory_title"))
    self.body.append(f"\n\\subsection*{{{title}}}\n")
    if not recipes:
        self.body.append(f"{_esc_latex(i18n_t(lang, 'pdf.no_recipes'))}\n")
        raise nodes.SkipNode
    self.body.append(
        "\\begin{longtable}{p{0.40\\linewidth}p{0.20\\linewidth}p{0.16\\linewidth}p{0.14\\linewidth}r}\n"
        "\\toprule\n"
        f"\\textbf{{{_esc_latex(i18n_t(lang, 'pdf.recipe_col'))}}} & "
        f"\\textbf{{{_esc_latex(i18n_t(lang, 'pdf.course_col'))}}} & "
        f"\\textbf{{{_esc_latex(i18n_t(lang, 'pdf.time_col'))}}} & "
        f"\\textbf{{{_esc_latex(i18n_t(lang, 'recipe.yield'))}}} & "
        f"\\textbf{{{_esc_latex(i18n_t(lang, 'pdf.page_col'))}}} \\\\\n"
        "\\midrule\n\\endhead\n"
    )
    for rec in recipes:
        rid = re.sub(r"[^a-zA-Z0-9_-]", "-", str(rec.get("id") or "recipe"))
        rtitle = _esc_latex(rec.get("title") or "")
        course = _esc_latex(", ".join(_node_courses(rec)))
        tot = _esc_latex(rec.get("total_raw") or "")
        yld = _esc_latex(rec.get("servings_raw") or "")
        self.body.append(f"{rtitle} & {course} & {tot} & {yld} & \\pageref{{recipe:{rid}}} \\\\\n")
    self.body.append("\\bottomrule\n\\end{longtable}\n")
    raise nodes.SkipNode


def latex_depart_recipe_index_node(self: Any, node: recipe_index_node) -> None:
    pass


def latex_visit_recipe_qty_node(self: Any, node: recipe_qty_node) -> None:
    raw = _esc_latex(node.get("raw") or node.astext())
    self.body.append(f"\\textbf{{{raw}}}")
    raise nodes.SkipNode


def latex_depart_recipe_qty_node(self: Any, node: recipe_qty_node) -> None:
    pass


def latex_visit_recipe_timer_node(self: Any, node: recipe_timer_node) -> None:
    raw = _esc_latex(node.get("raw") or node.astext())
    self.body.append(f"\\saffronTimer{{{raw}}}")
    raise nodes.SkipNode


def latex_depart_recipe_timer_node(self: Any, node: recipe_timer_node) -> None:
    pass


# ---------------------------------------------------------------------------
# Plain Text / Man / Texinfo Visitors
# ---------------------------------------------------------------------------
def _text_visit_recipe_card(self: Any, node: recipe_card_node) -> None:
    title = str(node.get("title") or "")
    self.new_state(0)
    self.add_text(f"{title}\n{'=' * len(title)}\n")
    meta = [
        f"{k}: {v}"
        for k, v in (
            ("Yield", node.get("servings_raw")),
            ("Prep", node.get("prep_raw")),
            ("Cook", node.get("cook_raw")),
            ("Total", node.get("total_raw")),
            ("Difficulty", node.get("difficulty")),
            ("Course", ", ".join(_node_courses(node))),
        )
        if v
    ]
    if meta:
        self.add_text(" | ".join(meta) + "\n")
    if node.get("summary"):
        self.add_text(f"\n{node['summary']}\n")


def _text_depart_recipe_card(self: Any, node: recipe_card_node) -> None:
    schema_url = str(node.get("schema_url") or "https://schema.org/Recipe")
    self.add_text(f"\nRecipe standard: {schema_url}\n")
    self.end_state()


def _text_visit_ingredients(self: Any, node: recipe_ingredients_node) -> None:
    self.new_state(0)
    self.add_text("Ingredients:\n")
    for ing in node.get("items") or []:
        amt = ing.get("amount_raw") or ""
        name = ing.get("name") or ""
        note = f" ({ing['note']})" if ing.get("note") else ""
        prefix = f"{amt} " if amt else ""
        self.add_text(f"  - {prefix}{name}{note}\n")
    self.end_state()
    raise nodes.SkipNode


def _text_visit_steps(self: Any, node: recipe_steps_node) -> None:
    self.new_state(0)
    self.add_text(f"{node.get('title') or 'Instructions'}:\n")


def _text_depart_steps(self: Any, node: recipe_steps_node) -> None:
    self.end_state()


def _text_visit_step(self: Any, node: recipe_step_node) -> None:
    self.add_text(f"  {node.get('number', 1)}. ")


def _text_depart_step(self: Any, node: recipe_step_node) -> None:
    self.add_text("\n")


def _text_visit_equipment(self: Any, node: recipe_equipment_node) -> None:
    self.add_text(f"{node.get('title') or 'Equipment'}: " + ", ".join(node.get("items") or []) + "\n")
    raise nodes.SkipNode


def _text_visit_nutrition(self: Any, node: recipe_nutrition_node) -> None:
    profile = node.get("nutrition_profile") or {}
    dec_sep = str(node.get("effective_decimal_sep") or ".")
    per_100g = list(profile.get("nutrients_per_100g") or [])
    if per_100g:
        ws = _nutrition_weight_summary(profile, dec_sep)
        ws_txt = f" [{ws}]" if ws else ""
        r100 = ", ".join(f"{it['label']}: {it['formatted']}" for it in per_100g)
        self.add_text(f"{node.get('title') or 'Nutrition'}{ws_txt}\n")
        if profile.get("is_auto_calculated") and profile.get("nutrition_source"):
            self.add_text(f"  Source: Auto-calculated from ingredients ({profile['nutrition_source']})\n")
        self.add_text(f"  Per 100 g (mixed): {r100}\n")
        per_serving = list(profile.get("nutrients_per_serving") or [])
        if per_serving:
            rserv = ", ".join(f"{it['label']}: {it['formatted']}" for it in per_serving)
            self.add_text(f"  {node.get('per') or 'per serving'}: {rserv}\n")
        raise nodes.SkipNode
    rows = ", ".join(f"{k}: {v}" for k, v in node.get("rows") or [])
    self.add_text(f"{node.get('title') or 'Nutrition'} ({node.get('per') or 'per serving'}): {rows}\n")
    raise nodes.SkipNode


def _text_visit_note(self: Any, node: recipe_note_node) -> None:
    self.new_state(2)
    self.add_text(f"[{node.get('title') or 'Note'}] ")


def _text_depart_note(self: Any, node: recipe_note_node) -> None:
    self.end_state()


def _text_visit_index(self: Any, node: recipe_index_node) -> None:
    self.new_state(0)
    if node.get("title"):
        self.add_text(f"{node['title']}\n")
    for rec in node.get("resolved_recipes") or []:
        self.add_text(f"  - {rec.get('title', '')} ({rec.get('course', '')}, {rec.get('total_raw', '')})\n")
    self.end_state()
    raise nodes.SkipNode


def _text_visit_inline(self: Any, node: nodes.Node) -> None:
    self.add_text(node.astext())
    raise nodes.SkipNode


def _noop(self: Any, node: Any) -> None:
    pass


# ---------------------------------------------------------------------------
# Standard Docutils AST Builders (Confluence, Hugo, AsciiDoc, Docx)
# ---------------------------------------------------------------------------
def _make_table(headers: list[str], rows: list[list[str]]) -> nodes.table:
    table = nodes.table()
    tgroup = nodes.tgroup(cols=len(headers))
    table += tgroup
    for _ in headers:
        tgroup += nodes.colspec(colwidth=1)
    thead = nodes.thead()
    hrow = nodes.row()
    for h in headers:
        entry = nodes.entry()
        entry += nodes.paragraph(text=str(h))
        hrow += entry
    thead += hrow
    tgroup += thead
    tbody = nodes.tbody()
    for r in rows:
        row = nodes.row()
        for cell in r:
            entry = nodes.entry()
            entry += nodes.paragraph(text=str(cell))
            row += entry
        tbody += row
    tgroup += tbody
    return table


def _inline_to_standard(node: nodes.Node) -> None:
    for q in list(node.findall(recipe_qty_node)):
        strong = nodes.strong(text=str(q.get("raw") or q.astext()))
        q.replace_self(strong)
    for t in list(node.findall(recipe_timer_node)):
        em = nodes.emphasis(text=f"[{t.get('raw') or t.astext()}]")
        t.replace_self(em)


def _ingredients_to_standard(node: recipe_ingredients_node) -> list[nodes.Node]:
    out: list[nodes.Node] = []
    block_title = str(node.get("group") or "")
    out.append(nodes.rubric(text="Ingredients"))
    rows: list[list[str]] = []
    for ing in node.get("items") or []:
        grp = str(ing.get("group") or block_title or "")
        name = str(ing.get("name") or "")
        if grp:
            name = f"[{grp}] {name}"
        rows.append([str(ing.get("amount_raw") or "—"), name, str(ing.get("note") or "")])
    if rows:
        out.append(_make_table(["Amount", "Ingredient", "Notes"], rows))
    return out


def _steps_to_standard(node: recipe_steps_node) -> list[nodes.Node]:
    out: list[nodes.Node] = [nodes.rubric(text=str(node.get("title") or "Instructions"))]
    ol = nodes.enumerated_list()
    for snode in list(node.children):
        if not isinstance(snode, recipe_step_node):
            continue
        _inline_to_standard(snode)
        li = nodes.list_item()
        for ch in list(snode.children):
            li += ch
        ol += li
    out.append(ol)
    return out


def _index_to_standard(node: recipe_index_node) -> list[nodes.Node]:
    out: list[nodes.Node] = []
    if node.get("title"):
        out.append(nodes.rubric(text=str(node["title"])))
    recipes = list(node.get("resolved_recipes") or [])
    if not recipes:
        out.append(nodes.paragraph(text="No recipes found."))
        return out
    rows: list[list[str]] = []
    for rec in recipes:
        rows.append(
            [
                str(rec.get("title") or ""),
                ", ".join(_node_courses(rec)),
                str(rec.get("cuisine") or ""),
                str(rec.get("total_raw") or ""),
                ", ".join(rec.get("diets") or []),
            ]
        )
    out.append(_make_table(["Recipe", "Course", "Cuisine", "Total Time", "Diet"], rows))
    return out


def _build_portable_recipe_children(card: recipe_card_node) -> list[nodes.Node]:
    children: list[nodes.Node] = []
    if card.get("summary"):
        children.append(nodes.paragraph(text=str(card["summary"])))

    meta_rows = [
        [k, str(v)]
        for k, v in (
            ("Yield", card.get("servings_raw")),
            ("Prep", card.get("prep_raw")),
            ("Cook", card.get("cook_raw")),
            ("Rest", card.get("rest_raw")),
            ("Total", card.get("total_raw")),
            ("Difficulty", card.get("difficulty")),
            ("Course", ", ".join(_node_courses(card))),
            ("Cuisine", card.get("cuisine")),
            ("Diet", ", ".join(card.get("diets") or [])),
            (
                "Oven",
                f"{card['temp']['c']} °C / {card['temp']['f']} °F" if card.get("temp") else "",
            ),
        )
        if v
    ]
    if meta_rows:
        children.append(_make_table(["Attribute", "Value"], meta_rows))

    for ch in list(card.children):
        if isinstance(ch, (recipe_hero_node, recipe_gallery_node)):
            for img in list(ch.findall(nodes.image)):
                children.append(img.deepcopy())
        elif isinstance(ch, recipe_ingredients_node):
            children.extend(_ingredients_to_standard(ch))
        elif isinstance(ch, recipe_steps_node):
            children.extend(_steps_to_standard(ch))
        elif isinstance(ch, recipe_equipment_node):
            children.append(nodes.rubric(text=str(ch.get("title") or "Equipment")))
            bl = nodes.bullet_list()
            for it in ch.get("items") or []:
                li = nodes.list_item()
                li += nodes.paragraph(text=str(it))
                bl += li
            children.append(bl)
        elif isinstance(ch, recipe_nutrition_node):
            profile = ch.get("nutrition_profile") or {}
            dec_sep = str(ch.get("effective_decimal_sep") or ".")
            per_100g = list(profile.get("nutrients_per_100g") or [])
            per_serving = list(profile.get("nutrients_per_serving") or [])
            if per_100g:
                ws = _nutrition_weight_summary(profile, dec_sep)
                children.append(nodes.rubric(text=str(ch.get("title") or "Nutrition")))
                if ws:
                    children.append(nodes.paragraph(text=ws))
                if profile.get("is_auto_calculated") and profile.get("nutrition_source"):
                    p_src = nodes.paragraph()
                    p_src += nodes.emphasis(
                        text=f"Auto-calculated from ingredients · {profile['nutrition_source']}"
                    )
                    children.append(p_src)
                serv_map = {str(it["label"]).lower(): it["formatted"] for it in per_serving}
                if per_serving:
                    nrows = [
                        [str(it["label"]), str(serv_map.get(str(it["label"]).lower(), "")), str(it["formatted"])]
                        for it in per_100g
                    ]
                    children.append(
                        _make_table(["Nutrient", str(ch.get("per") or "per serving"), "Per 100 g (mixed)"], nrows)
                    )
                else:
                    nrows = [[str(it["label"]), str(it["formatted"])] for it in per_100g]
                    children.append(_make_table(["Nutrient", "Per 100 g (mixed)"], nrows))
            else:
                children.append(
                    nodes.rubric(text=f"{ch.get('title') or 'Nutrition'} ({ch.get('per') or 'per serving'})")
                )
                nrows = [[str(k), str(v)] for k, v in ch.get("rows") or []]
                if nrows:
                    children.append(_make_table(["Nutrient", "Amount"], nrows))
        elif isinstance(ch, recipe_note_node):
            _inline_to_standard(ch)
            admon = nodes.admonition()
            admon += nodes.title(text=str(ch.get("title") or "Kitchen Note"))
            for nc in list(ch.children):
                admon += nc
            children.append(admon)
        else:
            _inline_to_standard(ch)
            children.append(ch)
    schema_url = str(card.get("schema_url") or "https://schema.org/Recipe")
    ref_p = nodes.paragraph()
    ref_p += nodes.Text("Recipe standard: ")
    ref_p += nodes.reference(text="schema.org/Recipe", refuri=schema_url)
    children.append(ref_p)
    return children


_LATEX_TRIVIAL_TYPES = (nodes.title, nodes.target, addnodes.index, nodes.comment)


def _latex_significant_children(container: nodes.Element) -> list[nodes.Node]:
    out: list[nodes.Node] = []
    for ch in container.children:
        if isinstance(ch, _LATEX_TRIVIAL_TYPES):
            continue
        if isinstance(ch, (addnodes.start_of_file, nodes.compound)):
            out.extend(_latex_significant_children(ch))
            continue
        out.append(ch)
    return out


def _latex_starts_with_recipe_card(sec: nodes.Element) -> bool:
    sig = _latex_significant_children(sec)
    return bool(sig and isinstance(sig[0], recipe_card_node))


class _SaffronLaTeXTranslator(LaTeXTranslator):
    """Emit Saffron hero/chapter/part-subtitle hooks on the assembled LaTeX doctree."""

    def visit_section(self, node: nodes.Element) -> None:
        if not self.this_is_the_title:
            next_level = self.sectionlevel + 1
            sec_cmd = (
                self.sectionnames[next_level]
                if 0 <= next_level < len(self.sectionnames)
                else self.sectionnames[-1]
            )
            if sec_cmd in ("chapter", "section") and _latex_starts_with_recipe_card(node):
                self.body.append("\n\\saffronPrepareRecipeSection\n")
            elif sec_cmd == "part":
                raw_doc = str(node.get("docname") or "").strip()
                raw_key = raw_doc.split("/", 1)[0].strip() if raw_doc else ""
                if not raw_key or raw_key == "index":
                    title_el = next((t for t in node.children if isinstance(t, nodes.title)), None)
                    raw_key = title_el.astext().strip() if title_el is not None else ""
                part_key = re.sub(r"[^a-z0-9]+", "-", fold_text(raw_key)).strip("-")
                if part_key:
                    self.body.append(f"\n\\saffronSetPartBgKey{{{part_key}}}\n")
                sig = _latex_significant_children(node)
                child_sections = [ch for ch in sig if isinstance(ch, nodes.section)]
                non_section = [ch for ch in sig if not isinstance(ch, nodes.section)]
                if (
                    child_sections
                    and len(non_section) == 1
                    and isinstance(non_section[0], nodes.paragraph)
                ):
                    intro_txt = " ".join(non_section[0].astext().split()).strip()
                    if intro_txt and len(intro_txt) <= 260:
                        self.body.append(f"\n\\saffronSetPartSubtitle{{{_esc_latex(intro_txt)}}}\n")
                        skip = getattr(self, "_saffron_skip_nodes", None)
                        if skip is None:
                            skip = set()
                            self._saffron_skip_nodes = skip
                        skip.add(id(non_section[0]))
            elif sec_cmd == "chapter":
                sig = _latex_significant_children(node)
                child_sections = [ch for ch in sig if isinstance(ch, nodes.section)]
                non_section = [ch for ch in sig if not isinstance(ch, nodes.section)]
                if (
                    child_sections
                    and not non_section
                    and _latex_starts_with_recipe_card(child_sections[0])
                ):
                    self.body.append("\n\\saffronPrepareRecipeChapter\n")
        super().visit_section(node)

    def visit_paragraph(self, node: nodes.Element) -> None:
        if id(node) in getattr(self, "_saffron_skip_nodes", ()):
            raise nodes.SkipNode
        super().visit_paragraph(node)


class RecipeLatexLayoutPostTransform(SphinxPostTransform):
    """Group ingredients + equipment beside instructions in a two-column LaTeX spread."""

    default_priority = 450
    builders = ("latex",)

    def run(self, **kwargs: Any) -> None:
        for card in list(self.document.findall(recipe_card_node)):
            if any(isinstance(ch, recipe_pdf_spread_node) for ch in card.children):
                continue
            heroes: list[nodes.Node] = []
            ing_nodes: list[nodes.Node] = []
            equip_nodes: list[nodes.Node] = []
            step_nodes: list[nodes.Node] = []
            notes: list[nodes.Node] = []
            galleries: list[nodes.Node] = []
            nutrs: list[nodes.Node] = []
            others: list[nodes.Node] = []
            for ch in list(card.children):
                if isinstance(ch, recipe_hero_node):
                    heroes.append(ch)
                elif isinstance(ch, recipe_ingredients_node):
                    ing_nodes.append(ch)
                elif isinstance(ch, recipe_equipment_node):
                    equip_nodes.append(ch)
                elif isinstance(ch, recipe_steps_node):
                    step_nodes.append(ch)
                elif isinstance(ch, recipe_note_node):
                    notes.append(ch)
                elif isinstance(ch, recipe_gallery_node):
                    galleries.append(ch)
                elif isinstance(ch, recipe_nutrition_node):
                    nutrs.append(ch)
                else:
                    others.append(ch)
            if not (ing_nodes and step_nodes):
                continue
            for ch in list(card.children):
                card.remove(ch)
            for h in heroes:
                card += h
            spread = recipe_pdf_spread_node()
            for n in ing_nodes:
                spread += n
            for n in equip_nodes:
                spread += n
            spread += recipe_pdf_col_break_node()
            for n in step_nodes:
                spread += n
            card += spread
            for n in (*notes, *galleries, *nutrs, *others):
                card += n


class RecipePortablePostTransform(SphinxPostTransform):
    """Flatten recipe AST to standard docutils for Hugo, AsciiDoc, and Docx builders."""

    default_priority = 440
    builders = ("hugo", "asciidoc", "docx")

    def run(self, **kwargs: Any) -> None:
        for card in list(self.document.findall(recipe_card_node)):
            sec = nodes.container(classes=["saffron-portable-recipe"])
            sec += nodes.rubric(text=str(card.get("title") or "Recipe"))
            for ch in _build_portable_recipe_children(card):
                sec += ch
            card.replace_self(sec)
        for idx in list(self.document.findall(recipe_index_node)):
            box = nodes.container(classes=["saffron-portable-index"])
            for ch in _index_to_standard(idx):
                box += ch
            idx.replace_self(box)
        _inline_to_standard(self.document)


class RecipeConfluencePostTransform(SphinxPostTransform):
    """Convert recipe AST into native Confluence panels, tables, and lists."""

    default_priority = 440
    builders = ("confluence", "singleconfluence")

    def run(self, **kwargs: Any) -> None:
        try:
            from sphinxcontrib.confluencebuilder.nodes import confluence_panel
        except ImportError:
            confluence_panel = None

        for card in list(self.document.findall(recipe_card_node)):
            title = str(card.get("title") or "Recipe")
            if confluence_panel is not None:
                panel = confluence_panel("", ids=list(card.get("ids", [])))
                panel.params["title"] = title
                for ch in _build_portable_recipe_children(card):
                    # Convert recipe-note admonitions into nested panels cleanly
                    if isinstance(ch, nodes.admonition):
                        t_node = ch.next_node(nodes.title)
                        ntitle = t_node.astext() if t_node is not None else "Kitchen Note"
                        sub = confluence_panel("")
                        sub.params["title"] = ntitle
                        for nc in list(ch.children):
                            if nc is not t_node:
                                sub += nc
                        panel += sub
                    else:
                        panel += ch
                card.replace_self(panel)
            else:
                sec = nodes.container(classes=["saffron-confluence-recipe"])
                sec += nodes.rubric(text=title)
                for ch in _build_portable_recipe_children(card):
                    sec += ch
                card.replace_self(sec)

        for idx in list(self.document.findall(recipe_index_node)):
            box = nodes.container(classes=["saffron-confluence-index"])
            for ch in _index_to_standard(idx):
                box += ch
            idx.replace_self(box)
        _inline_to_standard(self.document)


# ---------------------------------------------------------------------------
# Fallback LaTeX Macros (used if PDF runs WITHOUT doxtr-pdf-layout-saffron)
# ---------------------------------------------------------------------------
_FALLBACK_LATEX_PREAMBLE = r"""
%% Saffron Recipe Fallback Macros (active when doxtr-pdf-layout-saffron is absent)
\providecommand{\saffronPrepareRecipeSection}{}
\providecommand{\saffronPrepareRecipeChapter}{}
\providecommand{\saffronSetPartBgKey}[1]{}
\providecommand{\saffronSetPartSubtitle}[1]{}
\providecommand{\saffronRecipeHeroImage}[1]{}
\providecommand{\saffronRenderRecipeHero}{}
\providecommand{\saffronSpreadSwitch}{\par\smallskip}
\providecommand{\saffronRecipeLocalizedName}[1]{{\itshape #1\par\smallskip}}
\providecommand{\saffronRecipeSubtitle}[1]{{\itshape #1\par\medskip}}
\providecommand{\saffronRecipeSummary}[1]{{#1\par\medskip}}
\providecommand{\saffronMetaItem}[2]{\textbf{#1:} #2\quad}
\providecommand{\saffronRecipeMeta}[1]{\noindent\rule{\linewidth}{0.4pt}\par\smallskip #1\par\smallskip\noindent\rule{\linewidth}{0.4pt}\par\medskip}
\providecommand{\saffronBadge}[1]{\fbox{\footnotesize #1}}
\providecommand{\saffronRecipeBadges}[1]{\noindent #1\par\medskip}
\providecommand{\saffronIngredientGroup}[1]{\par\smallskip\textbf{#1}\par}
\providecommand{\saffronIngredientRow}[3]{\noindent\makebox[0.24\linewidth][l]{\textbf{#1}} #2\ifx&#3&\else\ \textit{(#3)}\fi\par}
\providecommand{\saffronStep}[2]{\noindent\textbf{#1.} #2\par\smallskip}
\providecommand{\saffronEquipmentList}[2]{\par\smallskip\noindent\textbf{#1:} #2\par\smallskip}
\providecommand{\saffronNutritionStrip}[2]{\par\smallskip\noindent\textbf{#1:} #2\par\smallskip}
\providecommand{\saffronNutritionMixed}[4]{\par\smallskip\noindent\textbf{#1}\ifx&#2&\else\ \textit{(#2)}\fi\par\noindent\textbf{Per 100 g (mixed):} #4\ifx&#3&\else\par\noindent #3\fi\par\smallskip}
\providecommand{\saffronSchemaRef}[1]{\par\smallskip\noindent{\footnotesize\textit{Recipe standard:} \href{#1}{schema.org/Recipe}}\par}
\providecommand{\saffronTimer}[1]{\textbf{[#1]}}
\makeatletter
\@ifundefined{saffronRecipeCard}{%
  \newenvironment{saffronRecipeCard}[2]{\par\medskip\noindent\textbf{\large #1}\ifx&#2&\else\ \textit{(#2)}\fi\par\smallskip}{\par\medskip}%
}{}
\@ifundefined{saffronRecipeSpread}{%
  \newenvironment{saffronRecipeSpread}{}{}
}{}
\@ifundefined{saffronGallery}{%
  \newenvironment{saffronGallery}{\par\begin{center}}{\end{center}\par}
}{}
\@ifundefined{saffronIngredientsBox}{%
  \newenvironment{saffronIngredientsBox}[1]{\par\smallskip\noindent\textbf{#1}\par}{\par\smallskip}%
}{}
\@ifundefined{saffronSteps}{%
  \newenvironment{saffronSteps}[1]{\par\smallskip\noindent\textbf{#1}\par}{\par\smallskip}%
}{}
\@ifundefined{saffronNote}{%
  \newenvironment{saffronNote}[1]{\par\smallskip\noindent\textbf{#1:}\ }{\par\smallskip}%
}{}
\makeatother
"""


def _on_config_inited_fallback_latex(app: Any, config: Any) -> None:
    """Provide lightweight LaTeX macro fallbacks when ``doxtr_pdf_layout_saffron`` is not loaded."""
    if "doxtr_pdf_layout_saffron" in (getattr(app, "extensions", None) or {}):
        return
    le = dict(getattr(config, "latex_elements", None) or {})
    pre = str(le.get("preamble", "") or "")
    if "Saffron Recipe Fallback Macros" not in pre and "DOXTR PDF LAYOUT SAFFRON" not in pre:
        le["preamble"] = f"{pre}\n{_FALLBACK_LATEX_PREAMBLE}"
        config.latex_elements = le


def register_saffron_node_visitors(app: Any) -> None:
    specs = [
        (
            recipe_card_node,
            (html_visit_recipe_card_node, html_depart_recipe_card_node),
            (latex_visit_recipe_card_node, latex_depart_recipe_card_node),
            (_text_visit_recipe_card, _text_depart_recipe_card),
        ),
        (
            recipe_hero_node,
            (html_visit_recipe_hero_node, html_depart_recipe_hero_node),
            (latex_visit_recipe_hero_node, latex_depart_recipe_hero_node),
            (_noop, _noop),
        ),
        (
            recipe_gallery_node,
            (html_visit_recipe_gallery_node, html_depart_recipe_gallery_node),
            (latex_visit_recipe_gallery_node, latex_depart_recipe_gallery_node),
            (_noop, _noop),
        ),
        (
            recipe_ingredients_node,
            (html_visit_recipe_ingredients_node, html_depart_recipe_ingredients_node),
            (latex_visit_recipe_ingredients_node, latex_depart_recipe_ingredients_node),
            (_text_visit_ingredients, _noop),
        ),
        (
            recipe_steps_node,
            (html_visit_recipe_steps_node, html_depart_recipe_steps_node),
            (latex_visit_recipe_steps_node, latex_depart_recipe_steps_node),
            (_text_visit_steps, _text_depart_steps),
        ),
        (
            recipe_step_node,
            (html_visit_recipe_step_node, html_depart_recipe_step_node),
            (latex_visit_recipe_step_node, latex_depart_recipe_step_node),
            (_text_visit_step, _text_depart_step),
        ),
        (
            recipe_equipment_node,
            (html_visit_recipe_equipment_node, html_depart_recipe_equipment_node),
            (latex_visit_recipe_equipment_node, latex_depart_recipe_equipment_node),
            (_text_visit_equipment, _noop),
        ),
        (
            recipe_nutrition_node,
            (html_visit_recipe_nutrition_node, html_depart_recipe_nutrition_node),
            (latex_visit_recipe_nutrition_node, latex_depart_recipe_nutrition_node),
            (_text_visit_nutrition, _noop),
        ),
        (
            recipe_note_node,
            (html_visit_recipe_note_node, html_depart_recipe_note_node),
            (latex_visit_recipe_note_node, latex_depart_recipe_note_node),
            (_text_visit_note, _text_depart_note),
        ),
        (
            recipe_index_node,
            (html_visit_recipe_index_node, html_depart_recipe_index_node),
            (latex_visit_recipe_index_node, latex_depart_recipe_index_node),
            (_text_visit_index, _noop),
        ),
        (
            recipe_qty_node,
            (html_visit_recipe_qty_node, html_depart_recipe_qty_node),
            (latex_visit_recipe_qty_node, latex_depart_recipe_qty_node),
            (_text_visit_inline, _noop),
        ),
        (
            recipe_timer_node,
            (html_visit_recipe_timer_node, html_depart_recipe_timer_node),
            (latex_visit_recipe_timer_node, latex_depart_recipe_timer_node),
            (_text_visit_inline, _noop),
        ),
        (
            recipe_pdf_spread_node,
            (_noop, _noop),
            (latex_visit_recipe_pdf_spread_node, latex_depart_recipe_pdf_spread_node),
            (_noop, _noop),
        ),
        (
            recipe_pdf_col_break_node,
            (_noop, _noop),
            (latex_visit_recipe_pdf_col_break_node, latex_depart_recipe_pdf_col_break_node),
            (_noop, _noop),
        ),
        (
            recipe_latex_hook_node,
            (_noop, _noop),
            (latex_visit_recipe_latex_hook_node, latex_depart_recipe_latex_hook_node),
            (_noop, _noop),
        ),
    ]
    for cls, html_pair, latex_pair, text_pair in specs:
        app.add_node(
            cls,
            html=html_pair,
            latex=latex_pair,
            text=text_pair,
            man=text_pair,
            texinfo=text_pair,
        )


def register_saffron_transforms(app: Any) -> None:
    app.set_translator("latex", _SaffronLaTeXTranslator, override=True)
    app.add_post_transform(RecipeLatexLayoutPostTransform)
    app.add_post_transform(RecipePortablePostTransform)
    app.add_post_transform(RecipeConfluencePostTransform)
    app.connect("config-inited", _on_config_inited_fallback_latex, priority=970)
