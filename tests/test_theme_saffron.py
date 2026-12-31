"""Tests for ``doxtr_theme_saffron``: palettes, fonts, quantity engine, directives & ALL renderers."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image
from sphinx.application import Sphinx

import doxtr_theme_saffron as saffron_pkg
from doxtr_html_layout_core import THEME_SPEC_FORBIDDEN_HTML_OPTIONS
from doxtr_theme_core import (
    collect_font_files,
    collect_theme_fonts,
    find_unbundled_css_fonts,
    get_ai_style_guidance,
    get_brand_theme,
    get_contrast_ratio,
    validate_font_files,
)
from doxtr_theme_saffron.quantities import (
    compute_mixed_nutrition,
    compute_portion_nutrients,
    convert_unit,
    format_human_duration,
    format_iso_duration,
    parse_duration_minutes,
    parse_duration_seconds,
    parse_ingredient_line,
    parse_ingredients_lines,
    parse_iso_duration_minutes,
    parse_number,
    parse_quantity,
    parse_servings,
    parse_temperature,
    scale_recipe_ingredients,
)
from doxtr_theme_saffron.schema_recipe import (
    SCHEMA_ORG_RECIPE_URL,
    detect_recipe_format,
    load_schema_recipe,
    saffron_to_schema_jsonld,
    schema_to_saffron_model,
    serialize_schema_rdf,
)

_FORBIDDEN_LAYOUT_GEOMETRY_KEYS = frozenset(
    {
        "style",
        "border_radius",
        "frame_width",
        "frame_arc",
        "show_mac_dots",
        "cutaway_depth",
        "before_skip",
        "after_skip",
        "headsep",
        "footskip",
        "headheight",
        "footheight",
    }
)


def _walk_dict_keys(node: object, prefix: str = "") -> list[str]:
    found: list[str] = []
    if isinstance(node, dict):
        for k, v in node.items():
            full = f"{prefix}.{k}" if prefix else str(k)
            if k in _FORBIDDEN_LAYOUT_GEOMETRY_KEYS:
                found.append(full)
            found.extend(_walk_dict_keys(v, full))
    return found


def test_saffron_spec_guardrails() -> None:
    spec = get_brand_theme("saffron")
    assert spec is saffron_pkg.SAFFRON_THEME_SPEC
    assert spec.name == "saffron"
    assert spec.default_layout == "saffron"
    assert spec.dark_strategy == "auto"
    assert spec.wcag_level == 4.5

    assert Path(spec.branding.logo_light).is_file()
    assert Path(spec.branding.logo_dark).is_file()
    assert Path(spec.branding.favicon).is_file()

    for forbidden in THEME_SPEC_FORBIDDEN_HTML_OPTIONS:
        assert not spec.html_options.get(forbidden), f"Forbidden HTML option set: {forbidden}"

    assert _walk_dict_keys(spec.pdf_defaults) == []
    guidance = get_ai_style_guidance("saffron")
    assert "Crimson Text" in guidance
    assert "Lato" in guidance
    assert "IBM Plex Mono" in guidance


def test_saffron_wcag_aa_contrast() -> None:
    for mode_name, pal in (
        ("light", saffron_pkg.SAFFRON_LIGHT_PALETTE),
        ("dark", saffron_pkg.SAFFRON_DARK_PALETTE),
    ):
        for bg_name, bg in (("page", pal.page), ("surface", pal.surface), ("surface_alt", pal.surface_alt)):
            assert bg is not None
            assert get_contrast_ratio(pal.text, bg) >= 4.5, f"{mode_name} text vs {bg_name}"
            assert get_contrast_ratio(pal.text_muted, bg) >= 4.5, f"{mode_name} text_muted vs {bg_name}"
        for tok in ("primary", "secondary", "info", "success", "warning", "danger", "accent"):
            assert get_contrast_ratio(getattr(pal, tok), pal.page) >= 4.5, f"{mode_name} {tok} vs page"
        assert get_contrast_ratio(pal.extra["link"], pal.page) >= 4.5
        assert get_contrast_ratio(pal.extra["code_fg"], pal.extra["code_bg"]) >= 4.5


def test_saffron_bundled_static_fonts() -> None:
    spec = saffron_pkg.SAFFRON_THEME_SPEC
    reg = collect_theme_fonts(SimpleNamespace(), spec=spec)
    font_files = collect_font_files(reg)
    assert len(font_files) == 15
    names = {Path(p).name for p in font_files}
    assert "CrimsonText-Regular.ttf" in names
    assert "CrimsonText-SemiBold.ttf" in names
    assert "Lato-Medium.ttf" in names
    assert "Lato-SemiBold.ttf" in names
    assert "IBMPlexMono-Bold.ttf" in names
    validate_font_files(reg)
    assert find_unbundled_css_fonts(spec, reg) == []


def test_quantity_parser_and_conversions() -> None:
    assert parse_number("2") == (2.0, None, ".")
    assert parse_number("1.5") == (1.5, None, ".")
    assert parse_number("1,5") == (1.5, None, ",")
    assert parse_number("1/2") == (0.5, None, ".")
    assert parse_number("1 1/2") == (1.5, None, ".")
    assert parse_number("¾") == (0.75, None, ".")
    assert parse_number("2½") == (2.5, None, ".")
    assert parse_number("2–3") == (2.0, 3.0, ".")
    assert parse_number("1,5-2,0") == (1.5, 2.0, ",")

    q1 = parse_quantity("1,5 kg")
    assert q1.scalable and q1.value == 1.5 and q1.unit == "kg" and q1.decimal_style == ","

    q2 = parse_quantity("500g")
    assert q2.scalable and q2.value == 500.0 and q2.unit == "g"

    q3 = parse_quantity("1,5kg")
    assert q3.scalable and q3.value == 1.5 and q3.unit == "kg" and q3.decimal_style == ","

    q4 = parse_quantity("to taste")
    assert not q4.scalable and q4.value is None

    assert parse_servings("2 portions") == (2.0, "portions")
    assert parse_servings("12 buns") == (12.0, "buns")
    assert parse_duration_minutes("1 h 30 min") == 90
    assert parse_duration_seconds("25 min") == 1500
    assert parse_temperature("220 °C") == {"c": 220, "f": 428, "raw": "220 °C"}
    assert abs(convert_unit(1.5, "kg", "g") - 1500.0) < 1e-6
    assert abs(convert_unit(2, "EL", "ml") - 30.0) < 1e-6


def test_ingredient_line_parsing_and_scaling() -> None:
    lines = [
        "[Dough]",
        "1 kg | strong bread flour | sifted",
        "680 ml | warm water | 28 °C",
        "200 g | active sourdough starter",
        "22 g | fine sea salt",
        "3 large eggs, room temperature",
        "2–3 cloves garlic, minced",
        "Sea salt, to taste",
    ]
    parsed = parse_ingredients_lines(lines)
    assert len(parsed) == 7
    assert parsed[0].group == "Dough"
    assert parsed[0].name == "strong bread flour"
    assert parsed[0].note == "sifted"
    assert parsed[4].quantity.value == 3.0 and parsed[4].name == "large eggs"
    assert parsed[5].quantity.value == 2.0 and parsed[5].quantity.max_value == 3.0
    assert parsed[5].quantity.unit == "cloves"
    assert not parsed[6].scalable

    # Scale from servings (2 -> 4)
    res_serv = scale_recipe_ingredients(parsed, 2.0, target_servings=4.0)
    assert res_serv.scale_factor == 2.0
    assert res_serv.servings == 4.0
    assert res_serv.ingredients[0]["formatted"] == "2"
    assert res_serv.ingredients[0]["unit"] == "kg"
    assert res_serv.ingredients[1]["formatted"] == "1.36"
    assert res_serv.ingredients[1]["unit"] == "l"

    # Scale from limited resource: 1 kg flour -> 1,5 kg
    res_flour = scale_recipe_ingredients(
        parsed, 2.0, anchor_index=0, target_value=1.5, target_unit="kg", decimal_sep=","
    )
    assert abs(res_flour.scale_factor - 1.5) < 1e-6
    assert res_flour.servings == 3.0
    assert res_flour.ingredients[0]["is_anchor"] is True
    assert res_flour.ingredients[1]["formatted"] == "1,02"
    assert res_flour.ingredients[1]["unit"] == "l"
    assert res_flour.ingredients[3]["formatted"] == "33"

    # Cross-unit input: 750 g typed into 1 kg flour field
    res_cross = scale_recipe_ingredients(
        parsed, 2.0, anchor_index=0, target_value=750.0, target_unit="g"
    )
    assert abs(res_cross.scale_factor - 0.75) < 1e-6
    assert abs(res_cross.servings - 1.5) < 1e-6


def _make_recipe_project(tmp_path: Path) -> Path:
    src = tmp_path / "src"
    src.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (600, 400), (190, 95, 50)).save(src / "dish.png")
    (src / "conf.py").write_text(
        """
project = "Test Kitchen"
author = "Chef Tester"
extensions = ["doxtr_theme_saffron"]
""",
        encoding="utf-8",
    )
    (src / "index.rst").write_text(
        """
Test Kitchen
============

.. recipe-index::
   :title: All Recipes

.. toctree::
   :maxdepth: 2

   sourdough
""",
        encoding="utf-8",
    )
    (src / "sourdough.rst").write_text(
        """
Country Sourdough
=================

.. recipe:: Country Sourdough Boule
   :id: country-sourdough
   :subtitle: Slow-fermented hearth loaf
   :summary: Crisp blistered crust with open crumb.
   :servings: 2 loaves
   :prep: 30 min
   :cook: 45 min
   :rest: 12 h
   :difficulty: Intermediate
   :course: Bread & Baking
   :cuisine: Artisan
   :diet: vegan
   :tags: sourdough, flour, weekend
   :season: All Year
   :temp: 245 °C
   :image: dish.png
   :author: Chef Tester
   :date: 2026-12-20
   :rating: 4.9

   .. ingredients::
      [Dough]
      1 kg | strong bread flour | unbleached
      680 ml | warm water | 28 °C
      200 g | active starter
      22 g | fine sea salt
      Rice flour, for dusting

   .. steps::

      Autolyse flour and :qty:`640 ml` water for :timer:`45 min`.

      Mix in starter, salt, and remaining water. Bake at 245 °C for :timer:`20 min`.

   .. equipment::
      - Dutch oven (5 qt)
      - Bench scraper

   .. nutrition::
      :per: per slice

      Calories | 180 kcal
      Carbs | 36 g

   .. recipe-note::
      :type: tip
      :title: Baker's Tip

      Let the loaf cool for :timer:`1 h` before slicing.
""",
        encoding="utf-8",
    )
    return src


def test_multi_format_renderers_all_builders(tmp_path: Path) -> None:
    src = _make_recipe_project(tmp_path)

    # 1. HTML5
    html_out = tmp_path / "html"
    Sphinx(src, src, html_out, tmp_path / "dt_html", buildername="html").build(force_all=True)
    sd_html = (html_out / "sourdough.html").read_text(encoding="utf-8")
    idx_html = (html_out / "index.html").read_text(encoding="utf-8")
    assert 'data-saffron-recipe="true"' in sd_html
    assert 'data-base-qty="1"' in sd_html
    assert 'data-base-unit="kg"' in sd_html
    assert 'data-saffron-inline-qty' in sd_html
    assert 'data-saffron-timer-seconds="2700"' in sd_html
    assert "no-auto-image-adapt" in sd_html
    assert 'application/ld+json' in sd_html
    m_ld = re.search(r'<script type="application/ld\+json">(.*?)</script>', sd_html, re.DOTALL)
    assert m_ld is not None
    ld_data = json.loads(m_ld.group(1))
    assert ld_data["@type"] == "Recipe"
    assert ld_data["name"] == "Country Sourdough Boule"
    assert 'data-saffron-finder="true"' in idx_html
    assert "Country Sourdough Boule" in idx_html

    # 2. EPUB3 (zero JS, strict XML, zero <input>/<button>/JSON-LD)
    epub_out = tmp_path / "epub"
    Sphinx(src, src, epub_out, tmp_path / "dt_epub", buildername="epub").build(force_all=True)
    epub_files = list(epub_out.glob("*.epub"))
    assert len(epub_files) == 1
    with zipfile.ZipFile(epub_files[0]) as zf:
        names = set(zf.namelist())
        assert not any(n.endswith(("doxtr-core.js", "doxtr-recipe-calc.js", "doxtr-recipe-finder.js")) for n in names)
        for n in names:
            if n.endswith((".xhtml", ".svg", ".opf", ".xml", ".ncx")):
                ET.fromstring(zf.read(n))
        sd_xhtml = next(zf.read(n).decode("utf-8") for n in names if n.endswith("sourdough.xhtml"))
        assert "saffron-epub-recipe" in sd_xhtml
        assert "<input" not in sd_xhtml
        assert "<button" not in sd_xhtml
        assert "application/ld+json" not in sd_xhtml

    # 3. LaTeX
    tex_out = tmp_path / "latex"
    Sphinx(src, src, tex_out, tmp_path / "dt_latex", buildername="latex").build(force_all=True)
    tex_files = list(tex_out.glob("*.tex"))
    assert len(tex_files) == 1
    tex_txt = tex_files[0].read_text(encoding="utf-8")
    assert r"\begin{saffronRecipeCard}{Country Sourdough Boule}" in tex_txt
    assert r"\saffronIngredientRow{1 kg}{strong bread flour}{unbleached}" in tex_txt
    assert r"\saffronTimer{45 min}" in tex_txt

    # 4. Confluence (offline)
    conf_out = tmp_path / "confluence"
    Sphinx(
        src,
        src,
        conf_out,
        tmp_path / "dt_conf",
        buildername="confluence",
        confoverrides={
            "extensions": ["doxtr_theme_saffron", "sphinxcontrib.confluencebuilder", "sphinxcontrib.mermaid"],
            "confluence_publish": False,
        },
    ).build(force_all=True)
    conf_files = list(conf_out.rglob("*.conf"))
    assert conf_files
    conf_txt = "\n".join(p.read_text(encoding="utf-8", errors="ignore") for p in conf_files)
    assert "Country Sourdough Boule" in conf_txt
    assert "strong bread flour" in conf_txt

    # 5. Hugo (zero unknown_visit warnings!)
    hugo_out = tmp_path / "hugo"
    warn_buf: list[str] = []
    Sphinx(
        src,
        src,
        hugo_out,
        tmp_path / "dt_hugo",
        buildername="hugo",
        warning=SimpleNamespace(write=warn_buf.append, flush=lambda: None),
        confoverrides={"extensions": ["doxtr_theme_saffron", "doxtr_hugo"]},
    ).build(force_all=True)
    warnings_str = "".join(warn_buf)
    assert "unknown_visit" not in warnings_str
    md_files = list(hugo_out.rglob("*.md"))
    assert any("sourdough" in str(p) for p in md_files), f"Got md_files: {md_files}"
    sd_md = next(p.read_text(encoding="utf-8") for p in md_files if "sourdough" in str(p))
    assert "strong bread flour" in sd_md
    assert "Country Sourdough Boule" in sd_md

    # 6. Plain Text
    txt_out = tmp_path / "text"
    Sphinx(src, src, txt_out, tmp_path / "dt_txt", buildername="text").build(force_all=True)
    sd_txt = (txt_out / "sourdough.txt").read_text(encoding="utf-8")
    assert "Country Sourdough Boule" in sd_txt
    assert "strong bread flour" in sd_txt


def test_mixed_nutrition_engine_and_multi_format_per_100g(tmp_path: Path) -> None:
    # Exact Spaghetti Bolognese example: 500 g spaghetti + 375 g sauce = 875 g -> 100 g & 135 g
    comps = [
        {
            "name": "Cooked Spaghetti",
            "weight_g": 500,
            "basis": "total",
            "rows": [
                ("Calories", "790 kcal"),
                ("Protein", "29 g"),
                ("Carbs", "155 g"),
                ("Fat", "4.5 g"),
            ],
        },
        {
            "name": "Bolognese Sauce",
            "weight_g": 375,
            "basis": "total",
            "rows": [
                ("Calories", "540 kcal"),
                ("Protein", "36 g"),
                ("Carbs", "21 g"),
                ("Fat", "34 g"),
            ],
        },
    ]
    prof = compute_mixed_nutrition([], components=comps, per="per portion", base_servings=4.0)
    assert prof["total_weight_g"] == 875.0
    p100 = {it["label"]: it["formatted"] for it in prof["nutrients_per_100g"]}
    assert p100["Calories"] == "152 kcal"
    assert p100["Protein"] == "7.4 g"
    assert p100["Carbs"] == "20.1 g"
    assert p100["Fat"] == "4.4 g"

    eaten = compute_portion_nutrients(prof, 135.0)
    assert eaten["batch_percent"] == 15.4
    p135 = {it["label"]: it["formatted"] for it in eaten["nutrients"]}
    assert p135["Calories"] == "205 kcal"
    assert p135["Protein"] == "10 g"
    assert p135["Carbs"] == "27.2 g"
    assert p135["Fat"] == "5.9 g"

    # Simple serving-weight mode
    simple = compute_mixed_nutrition(
        [("Calories", "420 kcal"), ("Protein", "21 g")],
        per="per portion",
        base_servings=2.0,
        serving_weight_g=300.0,
    )
    assert simple["total_weight_g"] == 600.0
    s100 = {it["label"]: it["formatted"] for it in simple["nutrients_per_100g"]}
    assert s100["Calories"] == "140 kcal"
    assert s100["Protein"] == "7 g"

    # End-to-end Sphinx multi-format verification
    src = tmp_path / "mix_src"
    src.mkdir()
    (src / "conf.py").write_text(
        'project = "Mix Test"\nauthor = "Chef"\nextensions = ["doxtr_theme_saffron"]\n',
        encoding="utf-8",
    )
    (src / "index.rst").write_text(
        """
Mix Test
========

.. recipe:: Spaghetti Bolognese
   :id: spag-bol
   :servings: 4 portions

   .. ingredients::
      500 g | cooked spaghetti
      375 g | bolognese sauce

   .. steps::
      Simmer sauce for :timer:`20 min` and toss with pasta.

   .. nutrition::
      :title: Mixed Dish Nutrition

      [Cooked Spaghetti | 500 g]
      Calories | 790 kcal
      Protein | 29 g
      Carbs | 155 g
      Fat | 4.5 g

      [Bolognese Sauce | 375 g]
      Calories | 540 kcal
      Protein | 36 g
      Carbs | 21 g
      Fat | 34 g
""",
        encoding="utf-8",
    )

    html_out = tmp_path / "html"
    Sphinx(src, src, html_out, tmp_path / "dt_h", buildername="html").build(force_all=True)
    idx_html = (html_out / "index.html").read_text(encoding="utf-8")
    assert 'data-saffron-nutrition="true"' in idx_html
    assert "data-saffron-nutr-eaten" in idx_html
    assert "data-saffron-timer-key=\"spag-bol::0\"" in idx_html
    assert "152 kcal" in idx_html

    epub_out = tmp_path / "epub"
    Sphinx(src, src, epub_out, tmp_path / "dt_e", buildername="epub").build(force_all=True)
    ep = next(epub_out.glob("*.epub"))
    with zipfile.ZipFile(ep) as zf:
        txt = next(
            zf.read(n).decode("utf-8")
            for n in zf.namelist()
            if n == "index.xhtml" or n.endswith("/index.xhtml")
        )
        assert "Per 100 g (mixed)" in txt
        assert "152 kcal" in txt
        assert "<input" not in txt
        assert "doxtr-kitchen-timers.js" not in "\n".join(zf.namelist())
        assert "doxtr-nutrition-mix.js" not in "\n".join(zf.namelist())
        assert "doxtr-saffron-sw.js" not in "\n".join(zf.namelist())

    tex_out = tmp_path / "latex"
    Sphinx(src, src, tex_out, tmp_path / "dt_l", buildername="latex").build(force_all=True)
    tex_txt = next(tex_out.glob("*.tex")).read_text(encoding="utf-8")
    assert r"\saffronNutritionMixed" in tex_txt
    assert "152 kcal" in tex_txt

    txt_out = tmp_path / "text"
    Sphinx(src, src, txt_out, tmp_path / "dt_t", buildername="text").build(force_all=True)
    t_txt = (txt_out / "index.txt").read_text(encoding="utf-8")
    assert "Per 100 g (mixed):" in t_txt
    assert "152 kcal" in t_txt

    hugo_out = tmp_path / "hugo"
    Sphinx(
        src,
        src,
        hugo_out,
        tmp_path / "dt_hu",
        buildername="hugo",
        confoverrides={"extensions": ["doxtr_theme_saffron", "doxtr_hugo"]},
    ).build(force_all=True)
    hugo_txt = "\n".join(p.read_text(encoding="utf-8") for p in hugo_out.rglob("*.md"))
    assert "Per 100 g (mixed)" in hugo_txt
    assert "152 kcal" in hugo_txt

    conf_out = tmp_path / "conf"
    Sphinx(
        src,
        src,
        conf_out,
        tmp_path / "dt_c",
        buildername="confluence",
        confoverrides={
            "extensions": ["doxtr_theme_saffron", "sphinxcontrib.confluencebuilder", "sphinxcontrib.mermaid"],
            "confluence_publish": False,
        },
    ).build(force_all=True)
    conf_txt = "\n".join(p.read_text(encoding="utf-8", errors="ignore") for p in conf_out.rglob("*.conf"))
    assert "Per 100 g (mixed)" in conf_txt
    assert "152 kcal" in conf_txt


def test_schema_org_all_formats_and_roundtrip() -> None:
    # ISO 8601 duration parsing & formatting (including days)
    assert parse_iso_duration_minutes("PT15M") == 15
    assert parse_iso_duration_minutes("PT1H15M") == 75
    assert parse_iso_duration_minutes("P21D") == 30240
    assert parse_iso_duration_minutes("P21DT15M") == 30255
    assert parse_iso_duration_minutes("PT45S") == 1
    assert parse_duration_minutes("P2DT2H30M") == 3030
    assert format_human_duration(30255) == "21 d 15 min"
    assert format_iso_duration(30240) == "P21D"
    assert format_iso_duration(30255) == "P21DT15M"
    assert format_iso_duration(75) == "PT1H15M"

    base_ld = {
        "@context": "https://schema.org",
        "@type": "Recipe",
        "identifier": "lemon-pasta",
        "name": "Lemon Butter Pasta",
        "description": "Silky 20-minute pasta with Meyer lemon and Parmigiano.",
        "author": {"@type": "Person", "name": "Test Chef"},
        "datePublished": "2026-12-23",
        "recipeYield": "2 portions",
        "prepTime": "PT5M",
        "cookTime": "PT15M",
        "totalTime": "PT20M",
        "recipeCategory": "Mains",
        "recipeCuisine": "Italian",
        "suitableForDiet": ["https://schema.org/VegetarianDiet"],
        "keywords": "pasta, lemon, quick",
        "recipeIngredient": [
            "200 g tagliolini",
            "60 g unsalted butter",
            "1 lemon, zested and juiced",
        ],
        "recipeInstructions": [
            {"@type": "HowToStep", "text": "Boil 200 g pasta for 4 min until al dente."},
            {"@type": "HowToStep", "text": "Emulsify with 60 g butter and lemon zest."},
            {"@type": "HowToTip", "name": "Chef's Tip", "text": "Save a splash of pasta water."},
        ],
        "tool": [{"@type": "HowToTool", "name": "Wide skillet"}],
        "nutrition": {
            "@type": "NutritionInformation",
            "servingSize": "per portion (220 g)",
            "calories": "510 calories",
            "proteinContent": "15 g",
            "carbohydrateContent": "68 g",
            "fatContent": "20 g",
        },
        "aggregateRating": {"@type": "AggregateRating", "ratingValue": 4.8, "ratingCount": 1},
    }

    # 1) JSON-LD (direct dict, @graph, HTML script tag)
    for raw_ld in (
        json.dumps(base_ld),
        json.dumps({"@context": "https://schema.org", "@graph": [{"@type": "WebPage"}, base_ld]}),
        f'<html><head><script type="application/ld+json">{json.dumps(base_ld)}</script></head></html>',
    ):
        parsed, fmt = load_schema_recipe(raw_ld)
        assert fmt == "json-ld"
        model = schema_to_saffron_model(parsed)
        assert model["title"] == "Lemon Butter Pasta"
        assert model["prep_min"] == 5 and model["cook_min"] == 15 and model["total_min"] == 20
        assert model["diets"] == ["vegetarian"]
        assert len(model["ingredients"]) == 3
        assert len(model["steps"]) == 2
        assert len(model["notes"]) == 1
        assert model["equipment"] == ["Wide skillet"]
        assert model["nutrition"]["serving_weight_raw"] == "220 g"

    # 2) Microdata
    micro = """
    <div itemscope itemtype="https://schema.org/Recipe">
      <h1 itemprop="name">Lemon Butter Pasta</h1>
      <p itemprop="description">Silky 20-minute pasta.</p>
      <span itemprop="author" itemscope itemtype="https://schema.org/Person"><span itemprop="name">Test Chef</span></span>
      <time itemprop="prepTime" datetime="PT5M">5 min</time>
      <time itemprop="cookTime" datetime="PT15M">15 min</time>
      <span itemprop="recipeYield">2 portions</span>
      <span itemprop="recipeCategory">Mains</span>
      <link itemprop="suitableForDiet" href="https://schema.org/VegetarianDiet" />
      <ul>
        <li itemprop="recipeIngredient">200 g tagliolini</li>
        <li itemprop="recipeIngredient">60 g unsalted butter</li>
      </ul>
      <div itemprop="recipeInstructions" itemscope itemtype="https://schema.org/HowToStep">
        <p itemprop="text">Boil pasta for 4 min.</p>
      </div>
      <div itemprop="tool" itemscope itemtype="https://schema.org/HowToTool"><span itemprop="name">Wide skillet</span></div>
      <div itemprop="nutrition" itemscope itemtype="https://schema.org/NutritionInformation">
        <span itemprop="servingSize">per portion (220 g)</span>
        <span itemprop="calories">510 calories</span>
        <span itemprop="proteinContent">15 g</span>
      </div>
    </div>
    """
    m_data, m_fmt = load_schema_recipe(micro)
    assert m_fmt == "microdata"
    m_model = schema_to_saffron_model(m_data)
    assert m_model["title"] == "Lemon Butter Pasta"
    assert m_model["cook_min"] == 15
    assert len(m_model["ingredients"]) == 2
    assert m_model["steps"] == ["Boil pasta for 4 min."]
    assert m_model["equipment"] == ["Wide skillet"]
    assert m_model["diets"] == ["vegetarian"]
    assert m_model["nutrition"]["rows"][0] == ("Calories", "510 kcal")

    # 3) RDFa
    rdfa = """
    <div vocab="https://schema.org/" typeof="Recipe">
      <h1 property="name">Lemon Butter Pasta</h1>
      <p property="description">Silky 20-minute pasta.</p>
      <span property="author" typeof="Person"><span property="name">Test Chef</span></span>
      <time property="prepTime" datetime="PT5M">5 min</time>
      <time property="cookTime" datetime="PT15M">15 min</time>
      <span property="recipeYield">2 portions</span>
      <a property="suitableForDiet" href="https://schema.org/VeganDiet">Vegan</a>
      <ul>
        <li property="recipeIngredient">200 g tagliolini</li>
        <li property="recipeIngredient">60 g olive oil</li>
      </ul>
      <div property="recipeInstructions" typeof="HowToStep">
        <p property="text">Boil pasta for 4 min.</p>
      </div>
      <div property="nutrition" typeof="NutritionInformation">
        <span property="calories">490 calories</span>
      </div>
    </div>
    """
    r_data, r_fmt = load_schema_recipe(rdfa)
    assert r_fmt == "rdfa"
    r_model = schema_to_saffron_model(r_data)
    assert r_model["title"] == "Lemon Butter Pasta"
    assert r_model["diets"] == ["vegan"]
    assert len(r_model["ingredients"]) == 2
    assert r_model["steps"] == ["Boil pasta for 4 min."]
    assert r_model["nutrition"]["rows"] == [("Calories", "490 kcal")]

    # 4) W3C RDF round-trip (Turtle, RDF/XML, N-Triples) via rdflib — offline!
    for rdf_fmt in ("turtle", "rdfxml", "nt"):
        serialized = serialize_schema_rdf(base_ld, rdf_format=rdf_fmt)
        assert "Lemon Butter Pasta" in serialized
        assert detect_recipe_format(serialized) == rdf_fmt
        parsed_rdf, got_fmt = load_schema_recipe(serialized, fmt=rdf_fmt)
        assert got_fmt == rdf_fmt
        rdf_model = schema_to_saffron_model(parsed_rdf)
        assert rdf_model["title"] == "Lemon Butter Pasta"
        assert rdf_model["prep_min"] == 5 and rdf_model["cook_min"] == 15
        assert len(rdf_model["ingredients"]) == 3
        assert len(rdf_model["steps"]) == 2
        assert rdf_model["equipment"] == ["Wide skillet"]
        assert "vegetarian" in rdf_model["diets"]
        assert any(k == "Calories" and "510" in v for k, v in rdf_model["nutrition"]["rows"])

    # 5) Without Markup (Plain HTML & Plain Text)
    plain_html = """
    <div>
      <h1>Lemon Butter Pasta</h1>
      <p>Silky quick weeknight dish.</p>
      <p>By Test Chef | Prep: 5 min | Cook: 15 min | Yield: 2 portions</p>
      <h2>Ingredients</h2>
      <ul><li>200 g tagliolini</li><li>60 g butter</li></ul>
      <h2>Instructions</h2>
      <ol><li>Boil pasta for 4 min.</li><li>Toss with butter.</li></ol>
    </div>
    """
    ph_data, ph_fmt = load_schema_recipe(plain_html)
    assert ph_fmt == "none"
    ph_model = schema_to_saffron_model(ph_data)
    assert ph_model["title"] == "Lemon Butter Pasta"
    assert ph_model["prep_min"] == 5 and ph_model["cook_min"] == 15
    assert len(ph_model["ingredients"]) == 2
    assert len(ph_model["steps"]) == 2

    plain_txt = """
    Title: Lemon Butter Pasta
    Author: Test Chef
    Yield: 2 portions
    Prep: 5 min
    Cook: 15 min
    Ingredients:
    - 200 g tagliolini
    - 60 g butter
    Instructions:
    1. Boil pasta for 4 min.
    2. Toss with butter.
    """
    pt_data, pt_fmt = load_schema_recipe(plain_txt, fmt="none")
    assert pt_fmt == "none"
    pt_model = schema_to_saffron_model(pt_data)
    assert pt_model["title"] == "Lemon Butter Pasta"
    assert len(pt_model["ingredients"]) == 2
    assert len(pt_model["steps"]) == 2

    # Roundtrip saffron_to_schema_jsonld
    rt = saffron_to_schema_jsonld(
        {
            "id": "lemon-pasta",
            "title": "Lemon Butter Pasta",
            "summary": "Silky dish",
            "author": "Test Chef",
            "servings_raw": "2 portions",
            "prep_min": 5,
            "cook_min": 15,
            "diets": ["vegetarian"],
            "tags": ["pasta"],
            "ingredients": [{"amount_raw": "200 g", "name": "tagliolini", "note": "", "group": "Base"}],
            "steps_plain": ["Boil for 4 min."],
            "equipment": ["Skillet"],
            "notes": [{"note_type": "tip", "title": "Tip", "text": "Reserve pasta water."}],
            "nutrition": [{"label": "Calories", "value": "510 kcal"}],
            "nutrition_profile": {"per": "per portion", "serving_weight_g": 220},
        }
    )
    assert rt["@context"] == "https://schema.org"
    assert rt["@type"] == "Recipe"
    assert rt["suitableForDiet"] == ["https://schema.org/VegetarianDiet"]
    assert rt["nutrition"]["servingSize"] == "per portion (220 g)"


def test_schema_org_sphinx_export_and_download_links(tmp_path: Path) -> None:
    src = tmp_path / "schema_src"
    src.mkdir()
    Image.new("RGB", (400, 300), (195, 110, 58)).save(src / "pasta.png")
    pasta_ld = {
        "@context": "https://schema.org",
        "@type": "Recipe",
        "identifier": "ext-pasta",
        "name": "External JSON-LD Pasta",
        "description": "Loaded from external .jsonld file.",
        "recipeYield": "2 portions",
        "prepTime": "PT5M",
        "cookTime": "PT10M",
        "totalTime": "PT15M",
        "image": "pasta.png",
        "suitableForDiet": ["https://schema.org/VegetarianDiet"],
        "recipeIngredient": ["200 g pasta", "50 g butter"],
        "recipeInstructions": [
            {"@type": "HowToStep", "text": "Boil 200 g pasta for 9 min at 100 °C in a 24 cm pot."}
        ],
        "nutrition": {
            "@type": "NutritionInformation",
            "servingSize": "per portion (250 g)",
            "calories": "480 calories",
            "proteinContent": "14 g",
        },
    }
    (src / "ext-pasta.jsonld").write_text(json.dumps(pasta_ld, indent=2), encoding="utf-8")
    ttl_inline = serialize_schema_rdf(
        {
            "@context": "https://schema.org",
            "@type": "Recipe",
            "identifier": "ttl-toast",
            "name": "Turtle Toast",
            "recipeYield": "1 slice",
            "recipeIngredient": ["1 slice sourdough", "15 g butter"],
            "recipeInstructions": [{"@type": "HowToStep", "text": "Toast bread for 3 min."}],
        },
        rdf_format="turtle",
    )
    (src / "conf.py").write_text(
        'project = "Schema Test"\nauthor = "Chef"\nextensions = ["doxtr_theme_saffron"]\n'
        'doxtr_theme_saffron_default_format = "json-ld"\n'
        'doxtr_theme_saffron_export_jsonld = True\n',
        encoding="utf-8",
    )
    (src / "index.rst").write_text(
        "Schema Test\n===========\n\n.. toctree::\n\n   ext\n   ttl\n   micro\n   rdfa\n   plain\n",
        encoding="utf-8",
    )
    (src / "ext.rst").write_text("External\n========\n\n.. recipe::\n   :file: ext-pasta.jsonld\n", encoding="utf-8")
    (src / "ttl.rst").write_text(
        "Turtle\n======\n\n.. recipe::\n   :format: turtle\n\n"
        + "\n".join(f"   {ln}" for ln in ttl_inline.splitlines())
        + "\n",
        encoding="utf-8",
    )
    (src / "micro.rst").write_text(
        """Microdata
=========

.. recipe::
   :format: microdata

   <div itemscope itemtype="https://schema.org/Recipe">
     <h1 itemprop="name">Microdata Soup</h1>
     <span itemprop="recipeYield">2 bowls</span>
     <ul><li itemprop="recipeIngredient">300 g carrots</li></ul>
     <div itemprop="recipeInstructions" itemscope itemtype="https://schema.org/HowToStep">
       <p itemprop="text">Simmer for 20 min.</p>
     </div>
   </div>
""",
        encoding="utf-8",
    )
    (src / "rdfa.rst").write_text(
        """RDFa
====

.. recipe::
   :format: rdfa

   <div vocab="https://schema.org/" typeof="Recipe">
     <h1 property="name">RDFa Salad</h1>
     <span property="recipeYield">2 plates</span>
     <ul><li property="recipeIngredient">150 g greens</li></ul>
     <div property="recipeInstructions" typeof="HowToStep">
       <p property="text">Toss and serve.</p>
     </div>
   </div>
""",
        encoding="utf-8",
    )
    (src / "plain.rst").write_text(
        """Plain
=====

.. recipe::
   :format: none

   Plain Omelette
   Yield: 1 portion
   Ingredients:
   - 2 eggs
   Instructions:
   1. Cook eggs for 3 min.
""",
        encoding="utf-8",
    )

    # HTML5 build + JSON-LD exports
    html_out = tmp_path / "html"
    Sphinx(src, src, html_out, tmp_path / "dt_h", buildername="html").build(force_all=True)
    ext_html = (html_out / "ext.html").read_text(encoding="utf-8")
    assert "data-saffron-download-jsonld" in ext_html
    assert SCHEMA_ORG_RECIPE_URL in ext_html
    assert "data-saffron-inline-qty" in ext_html
    assert 'data-saffron-timer-seconds="540"' in ext_html
    # Temperature and pan dimension must NOT become scalable quantities
    assert 'data-base-unit="cm"' not in ext_html
    assert 'data-base-unit="C"' not in ext_html

    for rid in ("ext-pasta", "ttl-toast", "microdata-soup", "rdfa-salad", "plain-omelette"):
        exp = html_out / "_static" / "recipes" / f"{rid}.jsonld"
        assert exp.is_file(), f"Missing exported JSON-LD: {exp}"
        doc = json.loads(exp.read_text(encoding="utf-8"))
        assert doc["@type"] == "Recipe"

    # EPUB3: static schema link, NO JS, NO JSON-LD export or download attrs
    epub_out = tmp_path / "epub"
    Sphinx(src, src, epub_out, tmp_path / "dt_e", buildername="epub").build(force_all=True)
    ep = next(epub_out.glob("*.epub"))
    with zipfile.ZipFile(ep) as zf:
        names = zf.namelist()
        assert not any("_static/recipes/" in n for n in names)
        ext_xhtml = next(zf.read(n).decode("utf-8") for n in names if n.endswith("ext.xhtml"))
        assert SCHEMA_ORG_RECIPE_URL in ext_xhtml
        assert "download=" not in ext_xhtml
        assert "<script" not in ext_xhtml

    # LaTeX: \saffronSchemaRef emitted
    tex_out = tmp_path / "latex"
    Sphinx(src, src, tex_out, tmp_path / "dt_l", buildername="latex").build(force_all=True)
    tex_txt = next(tex_out.glob("*.tex")).read_text(encoding="utf-8")
    assert r"\saffronSchemaRef{https://schema.org/Recipe}" in tex_txt

    # Plain text, Hugo, Confluence
    txt_out = tmp_path / "text"
    Sphinx(src, src, txt_out, tmp_path / "dt_t", buildername="text").build(force_all=True)
    assert SCHEMA_ORG_RECIPE_URL in (txt_out / "ext.txt").read_text(encoding="utf-8")

    hugo_out = tmp_path / "hugo"
    Sphinx(
        src,
        src,
        hugo_out,
        tmp_path / "dt_hu",
        buildername="hugo",
        confoverrides={"extensions": ["doxtr_theme_saffron", "doxtr_hugo"]},
    ).build(force_all=True)
    assert SCHEMA_ORG_RECIPE_URL in "\n".join(p.read_text(encoding="utf-8") for p in hugo_out.rglob("*.md"))

    conf_out = tmp_path / "conf"
    Sphinx(
        src,
        src,
        conf_out,
        tmp_path / "dt_c",
        buildername="confluence",
        confoverrides={
            "extensions": ["doxtr_theme_saffron", "sphinxcontrib.confluencebuilder", "sphinxcontrib.mermaid"],
            "confluence_publish": False,
        },
    ).build(force_all=True)
    assert SCHEMA_ORG_RECIPE_URL in "\n".join(
        p.read_text(encoding="utf-8", errors="ignore") for p in conf_out.rglob("*.conf")
    )


def test_bundled_base_db_and_doxkitchen_coverage() -> None:
    from doxtr_theme_saffron.nutrition_db import (
        NutritionLookupEngine,
        compute_recipe_nutrition_from_ingredients,
        load_bundled_ingredients,
    )

    items = load_bundled_ingredients()
    assert len(items) >= 150
    seen_ids: set[str] = set()
    for it in items:
        assert it.id not in seen_ids
        seen_ids.add(it.id)
        assert it.density_g_per_ml is not None and it.density_g_per_ml > 0
        for pk, pv in it.portions.items():
            assert pv > 0, (it.id, pk)
        assert "calories" in it.per_100g

    dk_root = Path("/workspaces/docs/doxkitchen-dev/source")
    pantry_file = dk_root / "pantry.json"
    if not dk_root.is_dir():
        return
    engine = NutritionLookupEngine(pantry_path=pantry_file if pantry_file.is_file() else None)
    jsonld_files = sorted(dk_root.rglob("*.jsonld"))
    assert len(jsonld_files) >= 12
    for jf in jsonld_files:
        sd, _ = load_schema_recipe(jf.read_text(encoding="utf-8"), filename=str(jf))
        model = schema_to_saffron_model(sd)
        prof = compute_recipe_nutrition_from_ingredients(
            model["ingredients"],
            base_servings=model["base_servings"],
            yield_unit=model["yield_unit"],
            engine=engine,
        )
        cov = prof["coverage"]
        assert cov["unmatched"] == 0, f"{jf.name} unmatched: {cov['unmatched_names']}"
        assert cov["matched"] >= 5
        assert prof["total_weight_g"] and prof["total_weight_g"] > 100
        # Non-consumed boiling water excluded; dough warm water retained
        if model["id"] == "spaghetti-bolognese":
            rows_by_name = {r["name"].lower(): r for r in prof["ingredient_breakdown"]}
            assert rows_by_name["salted boiling water"]["status"] == "skipped_medium"
            assert rows_by_name["salted boiling water"]["grams"] == 0.0
        if model["id"] == "country-sourdough":
            rows_by_name = {r["name"].lower(): r for r in prof["ingredient_breakdown"]}
            assert rows_by_name["warm water"]["status"] == "matched"
            assert rows_by_name["warm water"]["grams"] == pytest.approx(680.0, rel=1e-3)


def test_nutrition_importers_pantry_off_and_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from doxtr_theme_saffron.cli import main as cli_main
    from doxtr_theme_saffron.nutrition_db import (
        NutritionLookupEngine,
        import_bls_file,
        import_custom_file,
        import_usda_json,
        parse_openfoodfacts_product,
    )

    db_path = tmp_path / "nutrition.db"

    # 1) USDA Foundation Foods ZIP import (nutrient #957 Atwater kcal, #269.3 sugars, foodPortions)
    usda_payload = {
        "FoundationFoods": [
            {
                "fdcId": 990001,
                "description": "Oil, olive, extra virgin",
                "foodCategory": {"description": "Fats and Oils"},
                "foodNutrients": [
                    {"nutrient": {"number": "957", "name": "Energy (Atwater General Factors)", "unitName": "kcal"}, "amount": 884},
                    {"nutrient": {"number": "203", "name": "Protein", "unitName": "g"}, "amount": 0.0},
                    {"nutrient": {"number": "205", "name": "Carbohydrate, by difference", "unitName": "g"}, "amount": 0.0},
                    {"nutrient": {"number": "204", "name": "Total lipid (fat)", "unitName": "g"}, "amount": 100.0},
                    {"nutrient": {"number": "269.3", "name": "Sugars, Total", "unitName": "g"}, "amount": 0.0},
                    {"nutrient": {"number": "307", "name": "Sodium, Na", "unitName": "mg"}, "amount": 2.0},
                ],
                "foodPortions": [
                    {"amount": 1.0, "measureUnit": {"abbreviation": "tbsp", "name": "tablespoon"}, "modifier": "", "gramWeight": 13.5},
                ],
            }
        ]
    }
    usda_zip = tmp_path / "usda_foundation.zip"
    with zipfile.ZipFile(usda_zip, "w") as zf:
        zf.writestr("foundation.json", json.dumps(usda_payload))
    res_usda = import_usda_json(usda_zip, db_path)
    assert res_usda["imported"] == 1
    assert res_usda["portions"] >= 1

    # 2) BLS 4.0 CSV import (; delimiter, German comma decimals)
    bls_csv = tmp_path / "bls_sample.csv"
    bls_csv.write_text(
        "SBLS;ST;ENERCC;PROT;CHO;FAT;FIBT;NA\n"
        "E401100;Quark Magerstufe;67,5;12,3;4,1;0,3;0,0;40\n",
        encoding="utf-8",
    )
    res_bls = import_bls_file(bls_csv, db_path)
    assert res_bls["imported"] == 1

    # 3) Custom JSON import + Pantry override/alias/skip precedence
    custom_json = tmp_path / "custom.json"
    custom_json.write_text(
        json.dumps(
            {
                "source": "Test Custom",
                "ingredients": [
                    {"id": "magic-bean", "name": "Magic Bean", "calories": 250, "protein": 15, "carbs": 30, "fat": 8}
                ],
            }
        ),
        encoding="utf-8",
    )
    assert import_custom_file(custom_json, db_path)["imported"] == 1

    pantry = tmp_path / "pantry.json"
    pantry.write_text(
        json.dumps(
            {
                "source": "My Kitchen",
                "aliases": {"special bean": "magic-bean"},
                "skip": ["garnish flower"],
                "ingredients": [
                    {
                        "id": "olive-oil",
                        "name": "Estate Olive Oil",
                        "aliases": ["olive oil"],
                        "per_100g": {"calories": 900, "fatContent": 100.0},
                        "portions": {"tbsp": 14.0},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    eng = NutritionLookupEngine(db_path=db_path, pantry_path=pantry)
    rec, score, _ = eng.match_ingredient("olive oil")
    assert rec is not None and rec.source == "My Kitchen" and rec.per_100g["calories"] == 900.0 and score == 1.0
    rec_alias, _, _ = eng.match_ingredient("special bean")
    assert rec_alias is not None and rec_alias.id == "magic-bean"
    rec_skip, _, hints_skip = eng.match_ingredient("garnish flower")
    assert rec_skip is None and hints_skip.get("skip") == "true"
    rec_bls, _, _ = eng.match_ingredient("Quark Magerstufe")
    assert rec_bls is not None and rec_bls.per_100g["proteinContent"] == pytest.approx(12.3, rel=1e-3)
    rec_none, _, _ = eng.match_ingredient("nonexistent alien stardust")
    assert rec_none is None

    # 4) Open Food Facts normalization (offline mocked dict)
    off = parse_openfoodfacts_product(
        {
            "code": "1234567890",
            "product_name": "Hazelnut Spread",
            "brands": "TestBrand",
            "serving_quantity": 15,
            "nutriments": {
                "energy-kcal_100g": 539,
                "proteins_100g": 6.3,
                "carbohydrates_100g": 57.5,
                "fat_100g": 30.9,
                "salt_100g": 0.1,
            },
        }
    )
    assert off is not None
    assert off.id == "off-1234567890"
    assert off.per_100g["calories"] == 539.0
    assert off.per_100g["sodiumContent"] == pytest.approx(40.0)
    assert off.portions["serving"] == 15.0

    # 5) CLI info, lookup, compute --write
    assert cli_main(["nutrition", "info", "--db", str(db_path), "--pantry", str(pantry), "--json"]) == 0
    info_out = json.loads(capsys.readouterr().out)
    assert info_out["sqlite_count"] == 3 and info_out["pantry_count"] == 1

    assert cli_main(["nutrition", "lookup", "olive oil", "--db", str(db_path), "--pantry", str(pantry), "--json"]) == 0
    lkp_out = json.loads(capsys.readouterr().out)
    assert lkp_out[0]["source"] == "My Kitchen"

    rec_file = tmp_path / "toast.jsonld"
    rec_file.write_text(
        json.dumps(
            {
                "@context": "https://schema.org",
                "@type": "Recipe",
                "identifier": "olive-toast",
                "name": "Olive Oil Toast",
                "recipeYield": "1 serving",
                "recipeIngredient": ["2 tbsp olive oil", "100 g bread flour"],
                "recipeInstructions": [{"@type": "HowToStep", "text": "Mix and bake."}],
            }
        ),
        encoding="utf-8",
    )
    assert cli_main(["nutrition", "compute", str(rec_file), "--db", str(db_path), "--pantry", str(pantry), "--write"]) == 0
    written = json.loads(rec_file.read_text(encoding="utf-8"))
    assert written["@type"] == "Recipe"
    assert written["nutrition"]["@type"] == "NutritionInformation"
    assert "calories" in written["nutrition"]["calories"]
    assert any(p.get("name") == "nutritionSource" for p in written.get("additionalProperty", []))


def test_sphinx_auto_nutrition_all_builders(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    (src / "conf.py").write_text(
        'project = "AutoNutr"\n'
        'extensions = ["doxtr_theme_saffron"]\n'
        'doxtr_theme_saffron_nutrition_mode = "auto"\n',
        encoding="utf-8",
    )
    (src / "index.rst").write_text(
        "AutoNutr\n========\n\n"
        ".. recipe:: Simple Lemon Oil\n"
        "   :id: simple-lemon-oil\n"
        "   :servings: 2 portions\n\n"
        "   .. ingredients::\n\n"
        "      100 ml olive oil\n"
        "      2 lemons\n"
        "      Sea salt, to taste\n\n"
        "   .. steps::\n\n"
        "      1. Whisk together.\n\n"
        ".. recipe:: Forced Auto Override\n"
        "   :id: forced-auto\n"
        "   :servings: 2 portions\n"
        "   :nutrition: ingredients\n\n"
        "   .. ingredients::\n\n"
        "      200 g bread flour\n"
        "      100 ml water\n\n"
        "   .. nutrition::\n"
        "      :per: per portion\n\n"
        "      Calories | 9999 kcal\n\n"
        "   .. steps::\n\n"
        "      1. Knead.\n",
        encoding="utf-8",
    )

    html_out = tmp_path / "html"
    Sphinx(src, src, html_out, tmp_path / "dt_h", buildername="html").build(force_all=True)
    idx_html = (html_out / "index.html").read_text(encoding="utf-8")
    assert "data-saffron-nutrition" in idx_html
    assert "data-saffron-nutr-source" in idx_html
    assert "data-saffron-nutr-breakdown" in idx_html
    assert "9999 kcal" not in idx_html

    exported = json.loads((html_out / "_static" / "recipes" / "simple-lemon-oil.jsonld").read_text(encoding="utf-8"))
    assert exported["nutrition"]["@type"] == "NutritionInformation"
    assert "calories" in exported["nutrition"]["calories"]
    assert any(p.get("name") == "nutritionSource" for p in exported.get("additionalProperty", []))

    epub_out = tmp_path / "epub"
    Sphinx(src, src, epub_out, tmp_path / "dt_e", buildername="epub").build(force_all=True)
    ep = next(epub_out.glob("*.epub"))
    with zipfile.ZipFile(ep) as zf:
        xhtml = next(
            zf.read(n).decode("utf-8")
            for n in zf.namelist()
            if n == "index.xhtml" or n.endswith("/index.xhtml")
        )
        assert "Auto-calculated from ingredients" in xhtml
        assert "data-saffron-nutr-breakdown" not in xhtml
        assert "<script" not in xhtml

    tex_out = tmp_path / "latex"
    Sphinx(src, src, tex_out, tmp_path / "dt_l", buildername="latex").build(force_all=True)
    tex_txt = next(tex_out.glob("*.tex")).read_text(encoding="utf-8")
    assert "Auto-calculated from ingredients" in tex_txt

    txt_out = tmp_path / "text"
    Sphinx(src, src, txt_out, tmp_path / "dt_t", buildername="text").build(force_all=True)
    assert "Auto-calculated from ingredients" in " ".join((txt_out / "index.txt").read_text(encoding="utf-8").split())

    hugo_out = tmp_path / "hugo"
    Sphinx(
        src,
        src,
        hugo_out,
        tmp_path / "dt_hu",
        buildername="hugo",
        confoverrides={"extensions": ["doxtr_theme_saffron", "doxtr_hugo"]},
    ).build(force_all=True)
    assert "Auto-calculated from ingredients" in " ".join(
        "\n".join(p.read_text(encoding="utf-8") for p in hugo_out.rglob("*.md")).split()
    )

    conf_out = tmp_path / "conf"
    Sphinx(
        src,
        src,
        conf_out,
        tmp_path / "dt_c",
        buildername="confluence",
        confoverrides={
            "extensions": ["doxtr_theme_saffron", "sphinxcontrib.confluencebuilder", "sphinxcontrib.mermaid"],
            "confluence_publish": False,
        },
    ).build(force_all=True)
    assert "Auto-calculated from ingredients" in " ".join(
        "\n".join(p.read_text(encoding="utf-8", errors="ignore") for p in conf_out.rglob("*.conf")).split()
    )


def test_native_jsonld_parser_glob_and_all_builders(tmp_path: Path) -> None:
    import io
    from PIL import Image

    src = tmp_path / "src"
    (src / "images").mkdir(parents=True)
    (src / "mains").mkdir()
    (src / "legacy").mkdir()

    img_path = src / "images" / "dish.png"
    Image.new("RGB", (64, 48), color=(180, 90, 50)).save(img_path)

    (src / "conf.py").write_text(
        'project = "NativeJsonLd"\n'
        'author = "Chef"\n'
        'extensions = ["doxtr_theme_saffron"]\n'
        'doxtr_theme_saffron_nutrition_mode = "auto"\n',
        encoding="utf-8",
    )
    (src / "index.rst").write_text(
        "Native Cookbook\n===============\n\n"
        ".. recipe-index::\n   :title: All Dishes\n\n"
        ".. toctree::\n\n   mains/index\n   legacy/index\n",
        encoding="utf-8",
    )
    (src / "mains" / "index.rst").write_text(
        "Mains\n=====\n\n.. toctree::\n   :glob:\n\n   *\n",
        encoding="utf-8",
    )
    native_recipe = {
        "@context": "https://schema.org",
        "@type": "Recipe",
        "identifier": "garlic-pasta",
        "name": "Garlic Olive Oil Pasta",
        "description": "Fast weeknight pasta.",
        "recipeYield": "2 servings",
        "prepTime": "PT5M",
        "cookTime": "PT15M",
        "recipeCategory": "Mains",
        "recipeCuisine": "Italian",
        "image": {"@type": "ImageObject", "url": "../images/dish.png", "caption": "Garlic pasta"},
        "recipeIngredient": ["200 g spaghetti", "2 tbsp olive oil", "2 cloves garlic"],
        "recipeInstructions": [{"@type": "HowToStep", "text": "Cook pasta for 9 min and toss with garlic oil."}],
    }
    (src / "mains" / "garlic-pasta.jsonld").write_text(json.dumps(native_recipe, indent=2), encoding="utf-8")

    # Legacy wrappers: same-stem pair + explicit :file: reference (must emit ZERO collision/orphan warnings)
    (src / "legacy" / "index.rst").write_text(
        "Legacy\n======\n\n.. toctree::\n\n   same-stem\n   wrapper\n",
        encoding="utf-8",
    )
    same_stem_json = {
        "@context": "https://schema.org",
        "@type": "Recipe",
        "identifier": "same-stem-dish",
        "name": "Same Stem Dish",
        "recipeYield": "2 servings",
        "recipeIngredient": ["100 g bread flour", "60 ml water"],
        "recipeInstructions": [{"@type": "HowToStep", "text": "Mix and bake."}],
    }
    (src / "legacy" / "same-stem.jsonld").write_text(json.dumps(same_stem_json), encoding="utf-8")
    (src / "legacy" / "same-stem.rst").write_text(
        "Same Stem Dish\n==============\n\n.. recipe::\n   :file: same-stem.jsonld\n",
        encoding="utf-8",
    )
    ext_json = {
        "@context": "https://schema.org",
        "@type": "Recipe",
        "identifier": "ext-soup",
        "name": "External Soup",
        "recipeYield": "2 servings",
        "recipeIngredient": ["200 ml water", "1 tbsp olive oil"],
        "recipeInstructions": [{"@type": "HowToStep", "text": "Warm gently."}],
    }
    (src / "legacy" / "ext-soup.jsonld").write_text(json.dumps(ext_json), encoding="utf-8")
    (src / "legacy" / "wrapper.rst").write_text(
        "Wrapper Soup\n============\n\n.. recipe::\n   :file: ext-soup.jsonld\n",
        encoding="utf-8",
    )

    warn_buf = io.StringIO()
    html_out = tmp_path / "html"
    app_html = Sphinx(
        src, src, html_out, tmp_path / "dt_h", buildername="html", warning=warn_buf, status=io.StringIO()
    )
    app_html.build(force_all=True)
    warnings_txt = warn_buf.getvalue()
    assert "multiple files found" not in warnings_txt, warnings_txt
    assert "isn't included in any toctree" not in warnings_txt, warnings_txt
    assert "RemovedInSphinx10Warning" not in warnings_txt, warnings_txt

    pasta_html = (html_out / "mains" / "garlic-pasta.html").read_text(encoding="utf-8")
    assert "Garlic Olive Oil Pasta" in pasta_html
    assert 'data-saffron-remix-recipe="garlic-pasta"' in pasta_html
    assert 'data-recipe-docname="mains/garlic-pasta"' in pasta_html
    assert "dish.png" in pasta_html
    assert (html_out / "_images" / "dish.png").is_file()
    assert (html_out / "_static" / "recipes" / "garlic-pasta.jsonld").is_file()

    # Check index includes all 3 recipes (1 native + 2 legacy)
    idx_html = (html_out / "index.html").read_text(encoding="utf-8")
    for title in ("Garlic Olive Oil Pasta", "Same Stem Dish", "External Soup"):
        assert title in idx_html

    # EPUB3: zero Remix button, zero JS, valid XML
    epub_out = tmp_path / "epub"
    Sphinx(src, src, epub_out, tmp_path / "dt_e", buildername="epub").build(force_all=True)
    ep = next(epub_out.glob("*.epub"))
    with zipfile.ZipFile(ep) as zf:
        pasta_xhtml = next(zf.read(n).decode("utf-8") for n in zf.namelist() if n.endswith("garlic-pasta.xhtml"))
        assert "Garlic Olive Oil Pasta" in pasta_xhtml
        assert "data-saffron-remix-recipe" not in pasta_xhtml
        assert "<script" not in pasta_xhtml
        assert "<button" not in pasta_xhtml

    # LaTeX, Text, Hugo, Confluence
    tex_out = tmp_path / "latex"
    Sphinx(src, src, tex_out, tmp_path / "dt_l", buildername="latex").build(force_all=True)
    assert "Garlic Olive Oil Pasta" in next(tex_out.glob("*.tex")).read_text(encoding="utf-8")

    txt_out = tmp_path / "text"
    Sphinx(src, src, txt_out, tmp_path / "dt_t", buildername="text").build(force_all=True)
    assert "Garlic Olive Oil Pasta" in (txt_out / "mains" / "garlic-pasta.txt").read_text(encoding="utf-8")

    hugo_out = tmp_path / "hugo"
    Sphinx(
        src,
        src,
        hugo_out,
        tmp_path / "dt_hu",
        buildername="hugo",
        confoverrides={"extensions": ["doxtr_theme_saffron", "doxtr_hugo"]},
    ).build(force_all=True)
    assert "Garlic Olive Oil Pasta" in "\n".join(p.read_text(encoding="utf-8") for p in hugo_out.rglob("*.md"))

    conf_out = tmp_path / "conf"
    Sphinx(
        src,
        src,
        conf_out,
        tmp_path / "dt_c",
        buildername="confluence",
        confoverrides={
            "extensions": ["doxtr_theme_saffron", "sphinxcontrib.confluencebuilder", "sphinxcontrib.mermaid"],
            "confluence_publish": False,
        },
    ).build(force_all=True)
    assert "Garlic Olive Oil Pasta" in "\n".join(
        p.read_text(encoding="utf-8", errors="ignore") for p in conf_out.rglob("*.conf")
    )

    # Disabling native jsonld removes .jsonld from source_suffix
    html_off = tmp_path / "html_off"
    app_off = Sphinx(
        src,
        src,
        html_off,
        tmp_path / "dt_off",
        buildername="html",
        confoverrides={"doxtr_theme_saffron_native_jsonld": False},
    )
    assert ".jsonld" not in app_off.config.source_suffix


def test_cli_recipe_import_and_fork(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import io
    from datetime import date
    from doxtr_theme_saffron.cli import main as cli_main
    from doxtr_theme_saffron import recipe_io

    # 1) Local JSON-LD import + overwrite guard
    raw_json = tmp_path / "src.jsonld"
    raw_json.write_text(
        json.dumps(
            {
                "@context": "https://schema.org",
                "@type": "Recipe",
                "name": "Tomato &amp; Basil Pasta",
                "description": "<p>Bright &amp; simple.</p>",
                "recipeYield": "2 servings",
                "recipeIngredient": ["200 g spaghetti", "2 tbsp olive oil"],
                "recipeInstructions": [
                    {
                        "@type": "HowToSection",
                        "name": "Cook",
                        "itemListElement": [{"@type": "HowToStep", "text": "<b>Boil</b> for 9 min."}],
                    }
                ],
                "review": [{"author": "Noise"}],
                "video": {"name": "Ad"},
                "publisher": {"name": "Blog"},
            }
        ),
        encoding="utf-8",
    )
    out_mains = tmp_path / "book" / "source" / "mains"
    assert cli_main(["recipe", "import", str(raw_json), "--out", str(out_mains), "--json"]) == 0
    imp1 = json.loads(capsys.readouterr().out)
    doc1 = json.loads(Path(imp1["output_path"]).read_text(encoding="utf-8"))
    assert doc1["name"] == "Tomato & Basil Pasta"
    assert doc1["description"] == "Bright & simple."
    assert doc1["recipeInstructions"] == [{"@type": "HowToStep", "text": "Boil for 9 min."}]
    assert "review" not in doc1 and "video" not in doc1 and "publisher" not in doc1
    assert doc1["isBasedOn"] == "src.jsonld"
    # Overwrite rejected without --force
    assert cli_main(["recipe", "import", str(raw_json), "--out", str(out_mains)]) == 2
    capsys.readouterr()

    # 2) Local food-blog HTML with ld+json + --compute-nutrition + --with-rst
    blog_html = tmp_path / "blog.html"
    blog_html.write_text(
        "<html><head>"
        '<script type="application/ld+json">'
        '{"@context":"https://schema.org","@graph":[{"@type":"WebPage"},'
        '{"@type":"Recipe","name":"Lemon Oil Toast","recipeYield":"1 serving",'
        '"recipeIngredient":["2 tbsp olive oil","100 g bread flour"],'
        '"recipeInstructions":["Brush bread and toast for 5 min."],"review":[{"rating":5}]}]}'
        "</script></head><body>lots of blog story</body></html>",
        encoding="utf-8",
    )
    assert (
        cli_main(
            [
                "recipe",
                "import",
                str(blog_html),
                "--out",
                str(out_mains),
                "--compute-nutrition",
                "--with-rst",
                "--json",
            ]
        )
        == 0
    )
    imp2 = json.loads(capsys.readouterr().out)
    assert imp2["nutrition_computed"] is True
    assert imp2["rst_path"] and Path(imp2["rst_path"]).is_file()
    doc2 = json.loads(Path(imp2["output_path"]).read_text(encoding="utf-8"))
    assert doc2["nutrition"]["@type"] == "NutritionInformation"
    assert "calories" in doc2["nutrition"]["calories"]
    assert "review" not in doc2

    # 3) Local Microdata HTML
    md_html = tmp_path / "microdata.html"
    md_html.write_text(
        '<div itemscope itemtype="https://schema.org/Recipe">'
        '<h1 itemprop="name">Quick Salad</h1>'
        '<span itemprop="recipeIngredient">100 g spinach</span>'
        '<div itemprop="recipeInstructions">Toss well.</div>'
        "</div>",
        encoding="utf-8",
    )
    assert cli_main(["recipe", "import", str(md_html), "--out", str(out_mains), "--json"]) == 0
    imp3 = json.loads(capsys.readouterr().out)
    assert imp3["format"] == "microdata"
    assert imp3["slug"] == "quick-salad"

    # 4) Mocked HTTP URL + mocked image download
    class _FakeResp(io.BytesIO):
        def __init__(self, body: bytes, ctype: str) -> None:
            super().__init__(body)
            self.headers = {"Content-Type": ctype}

        def __enter__(self) -> "_FakeResp":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        @property
        def info(self) -> Any:
            return self

    class _FakeHeaders(dict):
        def get_content_charset(self) -> str:
            return "utf-8"

    def _fake_urlopen(req: Any, timeout: int = 20) -> _FakeResp:
        url = req.full_url if hasattr(req, "full_url") else str(req)
        if url.endswith("/hero"):
            r = _FakeResp(b"\x89PNG\r\n\x1a\nfakeimg", "image/png")
            r.headers = _FakeHeaders({"Content-Type": "image/png"})
            return r
        html_body = (
            '<script type="application/ld+json">'
            '{"@context":"https://schema.org","@type":"Recipe","name":"Remote Soup",'
            '"image":"https://example.org/hero","recipeIngredient":["300 ml water"],'
            '"recipeInstructions":["Boil water."]}</script>'
        ).encode("utf-8")
        r = _FakeResp(html_body, "text/html; charset=utf-8")
        r.headers = _FakeHeaders({"Content-Type": "text/html; charset=utf-8"})
        return r

    monkeypatch.setattr(recipe_io.urllib.request, "urlopen", _fake_urlopen)
    assert (
        cli_main(
            [
                "recipe",
                "import",
                "https://example.org/soup",
                "--out",
                str(out_mains),
                "--download-image",
                "--json",
            ]
        )
        == 0
    )
    imp4 = json.loads(capsys.readouterr().out)
    assert imp4["image_path"] and Path(imp4["image_path"]).is_file()
    doc4 = json.loads(Path(imp4["output_path"]).read_text(encoding="utf-8"))
    assert doc4["image"]["url"] == "../images/remote-soup.png"
    assert doc4["isBasedOn"] == "https://example.org/soup"

    # 5) Fork across chapter folders rewrites relative image path & records isBasedOn
    out_soups = tmp_path / "book" / "source" / "soups"
    assert (
        cli_main(
            [
                "recipe",
                "fork",
                imp4["output_path"],
                "--out",
                str(out_soups),
                "--title",
                "Spicy Remote Soup",
                "--author",
                "Fork Author",
                "--json",
            ]
        )
        == 0
    )
    fork_res = json.loads(capsys.readouterr().out)
    fork_doc = json.loads(Path(fork_res["output_path"]).read_text(encoding="utf-8"))
    assert fork_doc["identifier"] == "spicy-remote-soup"
    assert fork_doc["name"] == "Spicy Remote Soup"
    assert fork_doc["datePublished"] == date.today().isoformat()
    assert fork_doc["author"] == {"@type": "Person", "name": "Fork Author"}
    assert "remote-soup" in fork_doc["isBasedOn"]
    assert fork_doc["image"]["url"] == "../images/remote-soup.png"


def test_catalog_api_public_base_url_and_kitchen_connect(tmp_path: Path) -> None:
    src = tmp_path / "src"
    (src / "images").mkdir(parents=True)
    (src / "mains").mkdir()
    Image.new("RGB", (64, 48), color=(150, 80, 40)).save(src / "images" / "bowl.png")
    (src / "conf.py").write_text(
        'project = "OpenRecipeTest"\n'
        'extensions = ["doxtr_theme_saffron"]\n'
        'doxtr_theme_saffron_public_base_url = "https://openrecipe.eu"\n'
        'doxtr_theme_saffron_export_catalog_api = True\n'
        'doxtr_theme_saffron_kitchen_connect = True\n',
        encoding="utf-8",
    )
    (src / "index.rst").write_text("Root\n====\n\n.. toctree::\n\n   mains/index\n", encoding="utf-8")
    (src / "mains" / "index.rst").write_text("Mains\n=====\n\n.. toctree::\n   :glob:\n\n   *\n", encoding="utf-8")
    (src / "mains" / "warm-bowl.jsonld").write_text(
        json.dumps(
            {
                "@context": "https://schema.org",
                "@type": "Recipe",
                "identifier": "warm-bowl",
                "name": "Warm Grain Bowl",
                "recipeYield": "2 servings",
                "image": {"@type": "ImageObject", "url": "../images/bowl.png", "caption": "Warm bowl"},
                "recipeIngredient": ["100 g brown rice", "1 tbsp olive oil"],
                "recipeInstructions": [{"@type": "HowToStep", "text": "Cook and drizzle oil."}],
            }
        ),
        encoding="utf-8",
    )

    html_out = tmp_path / "html"
    Sphinx(src, src, html_out, tmp_path / "dt_h", buildername="html").build(force_all=True)
    exported = json.loads((html_out / "_static" / "recipes" / "warm-bowl.jsonld").read_text(encoding="utf-8"))
    assert exported["url"] == "https://openrecipe.eu/mains/warm-bowl.html#warm-bowl"
    assert exported["image"]["url"] == "https://openrecipe.eu/_images/bowl.png"

    catalog = json.loads((html_out / "api" / "v1" / "catalog.json").read_text(encoding="utf-8"))
    assert catalog["schema_version"] == 1
    assert catalog["base_url"] == "https://openrecipe.eu"
    assert catalog["count"] == 1
    entry = catalog["recipes"][0]
    assert entry["id"] == "warm-bowl"
    assert entry["image_url"] == "https://openrecipe.eu/_images/bowl.png"
    assert entry["jsonld_url"] == "https://openrecipe.eu/_static/recipes/warm-bowl.jsonld"
    assert len(entry["sha256"]) == 64

    page_html = (html_out / "mains" / "warm-bowl.html").read_text(encoding="utf-8")
    assert 'data-saffron-send-kitchen="warm-bowl"' in page_html
    assert 'data-saffron-personal-bar="warm-bowl"' in page_html

    # EPUB3 must stay 100% static and exclude kitchen-connect controls
    epub_out = tmp_path / "epub"
    Sphinx(src, src, epub_out, tmp_path / "dt_e", buildername="epub").build(force_all=True)
    ep = next(epub_out.glob("*.epub"))
    with zipfile.ZipFile(ep) as zf:
        assert not any("catalog.json" in n for n in zf.namelist())
        xhtml = next(zf.read(n).decode("utf-8") for n in zf.namelist() if n.endswith("warm-bowl.xhtml"))
        assert "data-saffron-send-kitchen" not in xhtml
        assert "data-saffron-personal-bar" not in xhtml
        assert "<script" not in xhtml


def test_multi_image_transfer_rendering_and_opt_out(tmp_path: Path, monkeypatch) -> None:
    from doxtr_theme_saffron.recipe_io import fork_recipe, import_recipe

    src = tmp_path / "src_multi"
    (src / "images").mkdir(parents=True)
    (src / "bread").mkdir()
    img_specs = {
        "hero.png": (190, 120, 60),
        "crumb.png": (210, 170, 110),
        "crust.png": (120, 80, 50),
        "step-knead.png": (180, 180, 170),
        "step-score.png": (160, 130, 90),
    }
    for fname, color in img_specs.items():
        Image.new("RGB", (64, 48), color=color).save(src / "images" / fname)

    recipe_doc = {
        "@context": "https://schema.org",
        "@type": "Recipe",
        "identifier": "hearth-loaf",
        "name": "Hearth Loaf",
        "recipeYield": "1 loaf",
        "image": [
            {"@type": "ImageObject", "url": "../images/hero.png", "caption": "Hearth Loaf"},
            {"@type": "ImageObject", "url": "../images/crumb.png", "caption": "Open crumb shot"},
            {"@type": "ImageObject", "url": "../images/crust.png", "caption": "Blistered crust"},
        ],
        "recipeIngredient": ["500 g bread flour", "350 ml water"],
        "recipeInstructions": [
            {
                "@type": "HowToStep",
                "text": "Knead until smooth.",
                "image": {"@type": "ImageObject", "url": "../images/step-knead.png", "caption": "Windowpane dough"},
            },
            {
                "@type": "HowToStep",
                "text": "Score the dough before baking.",
                "image": [{"@type": "ImageObject", "url": "../images/step-score.png", "caption": "Single ear score"}],
            },
        ],
    }
    recipe_file = src / "bread" / "hearth-loaf.jsonld"
    recipe_file.write_text(json.dumps(recipe_doc, indent=2), encoding="utf-8")
    (src / "conf.py").write_text(
        'project = "MultiImgTest"\n'
        'extensions = ["doxtr_theme_saffron"]\n'
        'doxtr_theme_saffron_public_base_url = "https://openrecipe.eu"\n'
        'doxtr_theme_saffron_export_catalog_api = True\n',
        encoding="utf-8",
    )
    (src / "index.rst").write_text("Root\n====\n\n.. toctree::\n\n   bread/index\n", encoding="utf-8")
    (src / "bread" / "index.rst").write_text("Bread\n=====\n\n.. toctree::\n   :glob:\n\n   *\n", encoding="utf-8")

    # HTML5 + exported JSON-LD + catalog.json
    html_out = tmp_path / "html_multi"
    Sphinx(src, src, html_out, tmp_path / "dt_mh", buildername="html").build(force_all=True)
    for fname in img_specs:
        assert (html_out / "_images" / fname).is_file(), f"Missing copied image {fname}"
    page_html = (html_out / "bread" / "hearth-loaf.html").read_text(encoding="utf-8")
    assert "saffron-recipe-gallery" in page_html
    assert "saffron-step-media" in page_html
    assert "Open crumb shot" in page_html
    assert "Windowpane dough" in page_html

    exported = json.loads((html_out / "_static" / "recipes" / "hearth-loaf.jsonld").read_text(encoding="utf-8"))
    assert isinstance(exported["image"], list) and len(exported["image"]) == 3
    assert exported["image"][0]["url"] == "https://openrecipe.eu/_images/hero.png"
    assert exported["image"][1]["url"] == "https://openrecipe.eu/_images/crumb.png"
    assert exported["image"][2]["url"] == "https://openrecipe.eu/_images/crust.png"
    assert exported["recipeInstructions"][0]["image"]["url"] == "https://openrecipe.eu/_images/step-knead.png"
    assert exported["recipeInstructions"][1]["image"]["url"] == "https://openrecipe.eu/_images/step-score.png"

    catalog = json.loads((html_out / "api" / "v1" / "catalog.json").read_text(encoding="utf-8"))
    entry = catalog["recipes"][0]
    assert entry["extra_images_count"] == 2
    assert entry["step_images_count"] == 2
    assert entry["extra_image_urls"] == [
        "https://openrecipe.eu/_images/crumb.png",
        "https://openrecipe.eu/_images/crust.png",
    ]

    # EPUB3, LaTeX, Text all build cleanly with gallery & step images
    epub_out = tmp_path / "epub_multi"
    Sphinx(src, src, epub_out, tmp_path / "dt_me", buildername="epub").build(force_all=True)
    ep = next(epub_out.glob("*.epub"))
    with zipfile.ZipFile(ep) as zf:
        xhtml = next(zf.read(n).decode("utf-8") for n in zf.namelist() if n.endswith("hearth-loaf.xhtml"))
        assert "saffron-epub-gallery" in xhtml
        assert "saffron-step-media" in xhtml

    latex_out = tmp_path / "latex_multi"
    Sphinx(src, src, latex_out, tmp_path / "dt_ml", buildername="latex").build(force_all=True)
    tex_txt = next(latex_out.glob("*.tex")).read_text(encoding="utf-8")
    assert "{crumb}.png" in tex_txt and "{step-knead}.png" in tex_txt

    text_out = tmp_path / "text_multi"
    Sphinx(src, src, text_out, tmp_path / "dt_mt", buildername="text").build(force_all=True)
    assert "Hearth Loaf" in (text_out / "bread" / "hearth-loaf.txt").read_text(encoding="utf-8")

    # Local import_recipe: default transfers ALL 5 images
    dest_all = tmp_path / "imp_all"
    res_all = import_recipe(str(recipe_file), out_dir=dest_all / "bread", download_image=True, include_extra_images=True)
    assert res_all["image_path"] is not None
    assert len(res_all["extra_image_paths"]) == 2
    assert len(res_all["step_image_paths"]) == 2
    assert res_all["images_downloaded"] == 5
    doc_all = json.loads(Path(res_all["output_path"]).read_text(encoding="utf-8"))
    assert len(doc_all["image"]) == 3
    assert doc_all["recipeInstructions"][0]["image"]["url"] == "../images/hearth-loaf-step-1.png"

    # Local import_recipe: include_extra_images=False omits extra product photos BUT keeps hero + ALL step photos
    dest_optout = tmp_path / "imp_optout"
    res_opt = import_recipe(str(recipe_file), out_dir=dest_optout / "bread", download_image=True, include_extra_images=False)
    assert res_opt["image_path"] is not None
    assert res_opt["extra_image_paths"] == []
    assert len(res_opt["step_image_paths"]) == 2
    assert res_opt["images_downloaded"] == 3
    doc_opt = json.loads(Path(res_opt["output_path"]).read_text(encoding="utf-8"))
    assert isinstance(doc_opt["image"], dict)
    assert doc_opt["recipeInstructions"][0]["image"]["url"] == "../images/hearth-loaf-step-1.png"
    assert doc_opt["recipeInstructions"][1]["image"]["url"] == "../images/hearth-loaf-step-2.png"

    # fork_recipe with copy_images=True and include_extra_images=False
    dest_fork = tmp_path / "fork_dest"
    (dest_fork / "images").mkdir(parents=True)
    fork_res = fork_recipe(
        recipe_file,
        out_dir=dest_fork / "mains",
        slug="hearth-copy",
        copy_images=True,
        include_extra_images=False,
    )
    assert len(fork_res["copied_images"]) == 3
    fork_doc = json.loads(Path(fork_res["output_path"]).read_text(encoding="utf-8"))
    assert fork_doc["image"]["url"] == "../images/hearth-copy.png"
    assert fork_doc["recipeInstructions"][0]["image"]["url"] == "../images/hearth-copy-step-1.png"
    assert fork_doc["recipeInstructions"][1]["image"]["url"] == "../images/hearth-copy-step-2.png"


def test_allergen_detection_food_exclusions_and_catalog_metadata(tmp_path: Path) -> None:
    from doxtr_theme_saffron.allergens import (
        detect_allergens,
        recipe_matches_exclusions,
        text_matches_excluded_food,
    )

    # False-positive guards
    assert "nuts" not in detect_allergens(["1 kg butternut squash", "1/2 tsp freshly grated nutmeg", "1 doughnut"])
    assert "eggs" not in detect_allergens(["2 Japanese eggplants", "1 aubergine"])
    assert "gluten" not in detect_allergens(["40 g almond flour", "1/3 cup buckwheat flour", "100 g rice flour", "gluten-free soy sauce"])
    assert "dairy" not in detect_allergens(["400 ml coconut milk", "2 tbsp peanut butter", "20 g cocoa butter", "1 butternut squash"])
    # Real allergen detections
    assert detect_allergens(["30 g toasted slivered almonds", "2 balls fresh burrata"]) == ["nuts", "dairy"]
    assert detect_allergens(["250 g extra-firm tofu", "2 tbsp white miso paste", "2 tbsp toasted sesame oil"]) == ["soy", "sesame"]
    assert detect_allergens(["750 g all-purpose flour", "375 g unsalted butter", "2 large eggs"]) == ["dairy", "gluten", "eggs"]

    # Word-boundary & singular/plural food exclusion matching
    assert text_matches_excluded_food("40 g almond flour", "almonds") is True
    assert text_matches_excluded_food("30 g toasted slivered almonds", "almond") is True
    assert text_matches_excluded_food("2 Japanese eggplants", "egg") is False
    assert text_matches_excluded_food("100 ml champagne", "ham") is False

    assert recipe_matches_exclusions(
        ["nuts", "dairy"],
        ["300 g broccolini", "30 g toasted slivered almonds"],
        title="Charred Broccolini",
        exclude_allergens=["nuts"],
    ) is True
    assert recipe_matches_exclusions(
        [],
        ["1 kg butternut squash", "1/2 tsp nutmeg"],
        title="Butternut Squash Velouté",
        exclude_allergens=["nuts"],
        exclude_foods=["almonds"],
    ) is False

    # Sphinx HTML build emits finder exclusion controls, card metadata, + Plan button, and catalog summary
    src = tmp_path / "src_alg"
    (src / "mains").mkdir(parents=True)
    (src / "conf.py").write_text(
        'project = "AllergenTest"\n'
        'extensions = ["doxtr_theme_saffron"]\n'
        'doxtr_theme_saffron_public_base_url = "https://openrecipe.eu"\n'
        'doxtr_theme_saffron_export_catalog_api = True\n',
        encoding="utf-8",
    )
    (src / "index.rst").write_text(
        "Recipes\n=======\n\n.. recipe-index::\n\n.. toctree::\n\n   mains/index\n",
        encoding="utf-8",
    )
    (src / "mains" / "index.rst").write_text("Mains\n=====\n\n.. toctree::\n   :glob:\n\n   *\n", encoding="utf-8")
    (src / "mains" / "almond-dish.jsonld").write_text(
        json.dumps(
            {
                "@context": "https://schema.org",
                "@type": "Recipe",
                "identifier": "almond-dish",
                "name": "Almond Broccolini",
                "recipeYield": "2 servings",
                "recipeIngredient": ["300 g broccolini", "30 g toasted slivered almonds"],
                "recipeInstructions": [{"@type": "HowToStep", "text": "Char and serve."}],
                "nutrition": {
                    "@type": "NutritionInformation",
                    "calories": "320 calories",
                    "proteinContent": "12 g",
                    "carbohydrateContent": "14 g",
                    "fatContent": "22 g",
                },
            }
        ),
        encoding="utf-8",
    )
    html_out = tmp_path / "html_alg"
    Sphinx(src, src, html_out, tmp_path / "dt_alg", buildername="html").build(force_all=True)

    index_html = (html_out / "index.html").read_text(encoding="utf-8")
    assert 'data-saffron-finder-exclude' in index_html
    assert 'data-saffron-avoid-allergen="nuts"' in index_html
    assert 'data-allergens="nuts"' in index_html
    assert "Contains: Tree Nuts" in index_html
    assert 'data-saffron-plan-add-card="almond-dish"' in index_html
    assert 'data-saffron-open-meal-plan' in index_html

    detail_html = (html_out / "mains" / "almond-dish.html").read_text(encoding="utf-8")
    assert "Contains: Tree Nuts" in detail_html
    assert 'data-saffron-plan-add="almond-dish"' in detail_html

    catalog = json.loads((html_out / "api" / "v1" / "catalog.json").read_text(encoding="utf-8"))
    entry = catalog["recipes"][0]
    assert entry["allergens"] == ["nuts"]
    assert entry["nutrition_summary"]["has_nutrition"] is True
    assert entry["nutrition_summary"]["per_serving"]["calories"] == 320.0
    assert entry["nutrition_summary"]["per_serving"].get("fiberContent", 0) > 0


def test_multilingual_i18n_folding_thesaurus_and_overlay(tmp_path: Path) -> None:
    from doxtr_theme_saffron.allergens import detect_allergens, text_matches_excluded_food
    from doxtr_theme_saffron.i18n import (
        SUPPORTED_LANGUAGES,
        fold_strip,
        fold_text,
        get_ui_catalog,
        query_matches_haystack,
        t,
    )
    from doxtr_theme_saffron.quantities import parse_duration_seconds

    assert SUPPORTED_LANGUAGES == ("en", "de", "fr", "it", "es", "mt")
    assert fold_strip("Ħobż tal-Malti") == "hobz tal malti"
    assert fold_text("Ħobż tal-Malti") == "hobz tal malti"

    # Cross-lingual search matching
    assert query_matches_haystack("Brot", "Country Sourdough Bread")
    assert query_matches_haystack("bread", "Baslerbrot")
    assert query_matches_haystack("Brot", "Ħobż tal-Malti")
    assert query_matches_haystack("hobz tal malti", "Ħobż tal-Malti")
    assert query_matches_haystack("maltese bread", "Ħobż tal-Malti")
    assert query_matches_haystack("pain", "Pane rustico")
    assert query_matches_haystack("ħobż", "Country Sourdough Loaf")

    # Cross-lingual allergen & food exclusion matching
    assert "gluten" in detect_allergens(["500 g dqiq tal-qamħ"])
    assert "dairy" in detect_allergens(["200 ml ħalib"])
    assert "nuts" in detect_allergens(["100 g lewż"])
    assert text_matches_excluded_food("100 g sliced almonds", "Mandeln")
    assert text_matches_excluded_food("100 g amandes effilées", "almond")
    assert text_matches_excluded_food("50 g lewż", "almonds")

    # Localized timer parsing
    assert parse_duration_seconds("20 Minuten") == 1200
    assert parse_duration_seconds("1 siegħa") == 3600
    assert parse_duration_seconds("15 minuti") == 900
    assert parse_duration_seconds("2 heures") == 7200

    # All 6 UI catalogs expose translated nav.recipes & allergen keys
    assert t("en", "nav.recipes") == "Recipes"
    assert t("de", "nav.recipes") == "Rezepte"
    assert t("fr", "nav.recipes") == "Recettes"
    assert t("it", "nav.recipes") == "Ricette"
    assert t("es", "nav.recipes") == "Recetas"
    assert t("mt", "nav.recipes") == "Riċetti"
    for code in SUPPORTED_LANGUAGES:
        cat = get_ui_catalog(code)
        assert cat["allergens"]["nuts"]
        assert cat["meal_slots"]["breakfast"]

    # Sidecar translation overlay preserves original name + canonical nutrition
    src = tmp_path / "src_i18n"
    (src / "bread").mkdir(parents=True)
    (src / "locales" / "de" / "recipes").mkdir(parents=True)
    (src / "conf.py").write_text(
        "\n".join(
            [
                "project = 'i18n Test'",
                "language = 'de'",
                "extensions = ['doxtr_theme_saffron']",
                "doxtr_theme_saffron_export_catalog_api = True",
                "doxtr_theme_saffron_translations_dir = 'locales'",
            ]
        ),
        encoding="utf-8",
    )
    (src / "index.rst").write_text(
        "Test\n====\n\n.. recipe-index::\n\n.. toctree::\n   :glob:\n\n   bread/*\n",
        encoding="utf-8",
    )
    (src / "bread" / "hobz-tal-malti.jsonld").write_text(
        json.dumps(
            {
                "@context": "https://schema.org",
                "@type": "Recipe",
                "identifier": "hobz-tal-malti",
                "inLanguage": "en",
                "name": "Ħobż tal-Malti",
                "alternateName": ["Maltese Sourdough Bread"],
                "description": "Traditional crusty Maltese sourdough hearth bread.",
                "recipeYield": "2 loaves",
                "recipeCategory": "Bread & Baking",
                "recipeCuisine": "Maltese",
                "recipeIngredient": ["500 g bread flour", "350 ml water", "10 g fine sea salt"],
                "recipeInstructions": [{"@type": "HowToStep", "text": "Bake for 40 min."}],
            }
        ),
        encoding="utf-8",
    )
    (src / "locales" / "de" / "recipes" / "hobz-tal-malti.json").write_text(
        json.dumps(
            {
                "localizedName": "Maltesisches Sauerteigbrot",
                "description": "Traditionelles knuspriges maltesisches Sauerteigbrot.",
                "recipeYield": "2 Laibe",
                "recipeCategory": "Brot & Backen",
                "recipeCuisine": "Maltesisch",
                "recipeIngredient": ["500 g Weizenbrotmehl", "350 ml Wasser", "10 g feines Meersalz"],
                "recipeInstructions": [{"@type": "HowToStep", "text": "40 Minuten backen."}],
            }
        ),
        encoding="utf-8",
    )
    out = tmp_path / "html_de"
    Sphinx(src, src, out, tmp_path / "dt_de", buildername="html").build(force_all=True)

    page = (out / "bread" / "hobz-tal-malti.html").read_text(encoding="utf-8")
    assert "Ħobż tal-Malti" in page
    assert "Maltesisches Sauerteigbrot" in page
    assert "Zutaten" in page
    assert "Zubereitung" in page
    assert "Weizenbrotmehl" in page
    assert "40 Minuten" in page
    assert "data-saffron-timer" in page
    assert "Enthält:" in page

    idx_html = (out / "index.html").read_text(encoding="utf-8")
    assert "Alle Kategorien" in idx_html
    assert "Ohne Schalenfrüchte" in idx_html
    assert "Maltesisches Sauerteigbrot" in idx_html

    cat = json.loads((out / "api" / "v1" / "catalog.json").read_text(encoding="utf-8"))
    rec = cat["recipes"][0]
    assert rec["title"] == "Ħobż tal-Malti"
    assert rec["localized_name"] == "Maltesisches Sauerteigbrot"
    assert "Maltese Sourdough Bread" in rec["alternate_names"]
    assert "Maltesisches Sauerteigbrot" in rec["alternate_names"]
    assert "brot" in rec["search_terms"]
    assert "bread" in rec["search_terms"]
    assert rec["nutrition_summary"]["has_nutrition"] is True

    # Regression: non-bread words ("panna", "ruspante", "brodo", "brodu") must never fire "bread"
    from doxtr_theme_saffron.i18n import derive_concept_terms, query_matches_haystack
    from doxtr_theme_saffron.allergens import text_matches_excluded_food

    non_bread_concepts = derive_concept_terms("100 ml panna fresca 1 l brodo vegetale 1 l brodu tal haxix ruspante")
    assert "brot" not in non_bread_concepts
    assert "bread" not in non_bread_concepts
    assert not query_matches_haystack("Brot", "100 ml panna fresca 1 l brodo vegetale")
    soupe_concepts = derive_concept_terms("2 c. à soupe câpres hachées")
    assert "soup" not in soupe_concepts
    assert "broth" not in soupe_concepts
    assert not query_matches_haystack("Brot", "1 l vegetable broth")
    assert not query_matches_haystack("Brot", "Hildabrötchen")
    assert query_matches_haystack("Brot", "Baslerbrot")
    assert query_matches_haystack("bread", "Baslerbrot")
    assert text_matches_excluded_food("30 g geröstete Mandelstifte", "Mandeln")
    assert text_matches_excluded_food("40 g Mandelmehl", "Mandeln")
    assert not text_matches_excluded_food("1 kg butternut squash", "nuts")

    # All 6 catalogs provide downloads.* and pdf.* keys
    for code in SUPPORTED_LANGUAGES:
        cat = get_ui_catalog(code)
        assert cat["nav"]["downloads"]
        assert cat["tools"]["downloads_title"]
        assert cat["downloads"]["page_title"]
        assert cat["downloads"]["pdf_light"]
        assert cat["downloads"]["pdf_dark"]
        assert cat["downloads"]["epub"]
        assert cat["pdf"]["edition"]
        assert cat["pdf"]["directory_title"]

    # Localized LaTeX output preserves original title + renders localized name & labels
    latex_de_out = tmp_path / "latex_de"
    Sphinx(src, src, latex_de_out, tmp_path / "dt_latex_de", buildername="latex").build(force_all=True)
    tex_de = next(latex_de_out.glob("*.tex")).read_text(encoding="utf-8")
    assert "Ħobż tal-Malti" in tex_de
    assert r"\saffronRecipeLocalizedName{Maltesisches Sauerteigbrot}" in tex_de
    assert r"\begin{saffronIngredientsBox}{Zutaten}" in tex_de
    assert r"\begin{saffronSteps}{Zubereitung}" in tex_de
    assert r"\saffronMetaItem{Menge}" in tex_de
    assert r"\textbf{Rezept}" in tex_de


def test_multi_value_recipe_category_all_formats_and_i18n(tmp_path: Path) -> None:
    """Multi-value recipeCategory arrays work cleanly across JSON-LD, HTML, EPUB, LaTeX, text, and i18n."""
    from doxtr_theme_saffron.schema_recipe import (
        normalize_recipe_categories,
        saffron_to_schema_jsonld,
        schema_to_saffron_model,
    )

    assert normalize_recipe_categories(["Desserts", "Mains", "desserts", "  "]) == ["Desserts", "Mains"]
    assert normalize_recipe_categories("Desserts, Mains, desserts") == ["Desserts", "Mains"]
    assert normalize_recipe_categories("Mains") == ["Mains"]

    base_ld = {
        "@context": "https://schema.org",
        "@type": "Recipe",
        "identifier": "griessbrei",
        "name": "Grießbrei",
        "recipeYield": "4 servings",
        "recipeCategory": ["Desserts", "Mains"],
        "recipeIngredient": ["1 l milk", "100 g semolina", "40 g sugar"],
        "recipeInstructions": [{"@type": "HowToStep", "text": "Simmer milk and semolina for 5 min."}],
    }
    model = schema_to_saffron_model(base_ld)
    assert model["course"] == "Desserts"
    assert model["courses"] == ["Desserts", "Mains"]
    assert model["course_key"] == "desserts"
    assert model["course_keys"] == ["desserts", "mains"]
    emitted = saffron_to_schema_jsonld(model, base_schema=base_ld)
    assert emitted["recipeCategory"] == ["Desserts", "Mains"]

    single_model = schema_to_saffron_model({**base_ld, "recipeCategory": "Mains"})
    assert saffron_to_schema_jsonld(single_model)["recipeCategory"] == "Mains"

    src = tmp_path / "src"
    (src / "desserts").mkdir(parents=True)
    (src / "mains").mkdir(parents=True)
    (src / "locales" / "de" / "recipes").mkdir(parents=True)
    (src / "conf.py").write_text(
        """
project = "Multi Cat Test"
extensions = ["doxtr_theme_saffron"]
doxtr_theme_saffron_export_catalog_api = True
doxtr_theme_saffron_translations_dir = "locales"
""",
        encoding="utf-8",
    )
    (src / "index.rst").write_text(
        """
Multi Cat Test
==============

.. recipe-index::
   :title: Explore Recipes

.. toctree::
   :maxdepth: 2

   desserts/index
   mains/index
""",
        encoding="utf-8",
    )
    (src / "desserts" / "index.rst").write_text(
        """
Desserts
========

.. toctree::
   :hidden:

   griessbrei

.. only:: html and not epub

   .. recipe-index::
      :course: Desserts
      :show-filters: false
      :columns: 3
""",
        encoding="utf-8",
    )
    (src / "mains" / "index.rst").write_text(
        """
Mains
=====

.. toctree::
   :hidden:

   pasta

.. only:: html and not epub

   .. recipe-index::
      :course: Mains
      :show-filters: false
      :columns: 3
""",
        encoding="utf-8",
    )
    (src / "desserts" / "griessbrei.rst").write_text(
        """
Grießbrei
=========

.. recipe:: Grießbrei
   :id: griessbrei
   :servings: 4 servings
   :course: Desserts, Mains

   .. ingredients::
      1 l | milk
      100 g | semolina
      40 g | sugar

   .. steps::
      Simmer gently for :timer:`5 min`.
""",
        encoding="utf-8",
    )
    (src / "mains" / "pasta.rst").write_text(
        """
Simple Pasta
============

.. recipe:: Simple Pasta
   :id: pasta
   :servings: 2 servings
   :course: Mains

   .. ingredients::
      200 g | pasta

   .. steps::
      Boil for :timer:`8 min`.
""",
        encoding="utf-8",
    )
    (src / "locales" / "de" / "recipes" / "griessbrei.json").write_text(
        json.dumps(
            {
                "localizedName": "Grießbrei",
                "recipeCategory": ["Desserts", "Hauptgerichte"],
                "recipeIngredient": ["1 l Milch", "100 g Grieß", "40 g Zucker"],
                "recipeInstructions": [{"@type": "HowToStep", "text": "5 Minuten köcheln lassen."}],
            }
        ),
        encoding="utf-8",
    )

    # Switch griessbrei to JSON-LD source so canonical base_schema + sidecar translations apply cleanly
    (src / "desserts" / "griessbrei.rst").unlink()
    (src / "desserts" / "griessbrei.jsonld").write_text(json.dumps(base_ld), encoding="utf-8")

    # EN build
    en_out = tmp_path / "html_en"
    Sphinx(src, src, en_out, tmp_path / "dt_en", buildername="html").build(force_all=True)
    en_idx = (en_out / "index.html").read_text(encoding="utf-8")
    assert 'data-course="desserts"' in en_idx
    assert 'data-courses="desserts|mains"' in en_idx
    assert "Desserts · Mains" in en_idx
    assert '<option value="desserts">Desserts</option>' in en_idx
    assert '<option value="mains">Mains</option>' in en_idx

    en_mains = (en_out / "mains" / "index.html").read_text(encoding="utf-8")
    assert "Grießbrei" in en_mains
    assert "Simple Pasta" in en_mains
    assert "../desserts/griessbrei.html" in en_mains
    assert "Explore Recipes" not in en_mains

    en_cat = json.loads((en_out / "api" / "v1" / "catalog.json").read_text(encoding="utf-8"))
    gb = next(r for r in en_cat["recipes"] if r["id"] == "griessbrei")
    assert gb["course"] == "Desserts"
    assert gb["courses"] == ["Desserts", "Mains"]
    assert gb["course_keys"] == ["desserts", "mains"]

    # DE build: localized kicker + canonical course_keys + canonical JSON-LD export
    de_out = tmp_path / "html_de"
    Sphinx(
        src,
        src,
        de_out,
        tmp_path / "dt_de",
        buildername="html",
        confoverrides={"language": "de"},
    ).build(force_all=True)
    de_mains = (de_out / "mains" / "index.html").read_text(encoding="utf-8")
    assert "Grießbrei" in de_mains
    assert "Desserts · Hauptgerichte" in de_mains
    de_idx = (de_out / "index.html").read_text(encoding="utf-8")
    assert de_idx.count("Hauptgerichte") >= 1
    assert '<option value="hauptgerichte">' not in de_idx
    assert '<option value="mains">Hauptgerichte</option>' in de_idx
    de_jsonld = json.loads((de_out / "_static" / "recipes" / "griessbrei.jsonld").read_text(encoding="utf-8"))
    assert de_jsonld["recipeCategory"] == ["Desserts", "Mains"]

    # LaTeX, EPUB, and plain text outputs
    tex_out = tmp_path / "latex"
    Sphinx(src, src, tex_out, tmp_path / "dt_tex", buildername="latex").build(force_all=True)
    tex = next(tex_out.glob("*.tex")).read_text(encoding="utf-8")
    assert "Desserts · Mains" in tex
    assert "Desserts, Mains" in tex

    epub_out = tmp_path / "epub"
    Sphinx(src, src, epub_out, tmp_path / "dt_epub", buildername="epub").build(force_all=True)
    ep = next(epub_out.glob("*.epub"))
    with zipfile.ZipFile(ep) as zf:
        ep_txt = "\n".join(zf.read(n).decode("utf-8", "ignore") for n in zf.namelist() if n.endswith(".xhtml"))
    assert "Desserts · Mains" in ep_txt

    txt_out = tmp_path / "text"
    Sphinx(src, src, txt_out, tmp_path / "dt_txt", buildername="text").build(force_all=True)
    txt = (txt_out / "desserts" / "griessbrei.txt").read_text(encoding="utf-8")
    assert "Course: Desserts, Mains" in txt


def test_hierarchical_subcategories_i18n_optgroup_and_grouped_category_page(tmp_path: Path) -> None:
    """2-level Category / Subcategory taxonomy works across schema, i18n, optgroups, and grouped pages."""
    from doxtr_theme_saffron.schema_recipe import (
        CANONICAL_CATEGORY_TREE,
        category_match_keys,
        normalize_recipe_categories,
        split_category_path,
    )
    from doxtr_theme_saffron.i18n import apply_recipe_translation, translate_enum_value

    assert len(CANONICAL_CATEGORY_TREE) == 8
    assert split_category_path("Breakfast / Eggs & Savory Skillets") == (
        "Breakfast & Brunch",
        "Eggs & Savory Skillets",
    )
    assert split_category_path("Pantry") == ("Pantry & Sauces", "")
    assert normalize_recipe_categories(["Custom, Name / Sub, One", "Desserts/Cakes & Tortes"]) == [
        "Custom, Name / Sub, One",
        "Desserts / Cakes & Tortes",
    ]
    assert category_match_keys(["Desserts / Puddings & Sweet Porridges", "Mains / Sweet Mains"]) == [
        "desserts",
        "desserts / puddings & sweet porridges",
        "mains",
        "mains / sweet mains",
    ]
    assert translate_enum_value("de", "courses", "Mains / Sweet Mains") == "Hauptgerichte › Süße Hauptgerichte"

    # Legacy sidecar translating only parent category must NOT drop subcategory!
    base_model = schema_to_saffron_model(
        {
            "@context": "https://schema.org",
            "@type": "Recipe",
            "identifier": "griessbrei",
            "name": "Grießbrei",
            "recipeYield": "4 servings",
            "recipeCategory": ["Desserts / Puddings & Sweet Porridges", "Mains / Sweet Mains"],
            "recipeIngredient": ["1 l milk", "100 g semolina"],
            "recipeInstructions": [{"@type": "HowToStep", "text": "Simmer 5 min."}],
        }
    )
    tr_de = apply_recipe_translation(base_model, {"localizedName": "Grießbrei", "recipeCategory": "Desserts"}, "de")
    assert tr_de["courses"] == ["Desserts › Puddings & süße Breie", "Hauptgerichte › Süße Hauptgerichte"]
    assert "desserts" in tr_de["category_keys"]
    assert "mains / sweet mains" in tr_de["category_keys"]

    src = tmp_path / "src_sub"
    (src / "desserts").mkdir(parents=True)
    (src / "mains").mkdir(parents=True)
    (src / "conf.py").write_text(
        'project = "SubCatTest"\nextensions = ["doxtr_theme_saffron"]\ndoxtr_theme_saffron_export_catalog_api = True\n',
        encoding="utf-8",
    )
    (src / "index.rst").write_text(
        "SubCatTest\n==========\n\n.. recipe-index::\n\n.. toctree::\n   :maxdepth: 2\n\n   desserts/index\n   mains/index\n",
        encoding="utf-8",
    )
    (src / "desserts" / "index.rst").write_text(
        "Desserts\n========\n\n.. toctree::\n   :hidden:\n\n   griessbrei\n\n"
        ".. only:: html and not epub\n\n   .. recipe-index::\n      :course: Desserts\n      :show-filters: false\n      :group-by-subcategory: true\n",
        encoding="utf-8",
    )
    (src / "mains" / "index.rst").write_text(
        "Mains\n=====\n\n.. toctree::\n   :hidden:\n\n   pasta\n\n"
        ".. only:: html and not epub\n\n   .. recipe-index::\n      :course: Mains\n      :show-filters: false\n      :group-by-subcategory: true\n",
        encoding="utf-8",
    )
    (src / "desserts" / "griessbrei.jsonld").write_text(
        json.dumps(
            {
                "@context": "https://schema.org",
                "@type": "Recipe",
                "identifier": "griessbrei",
                "name": "Grießbrei",
                "recipeCategory": ["Desserts / Puddings & Sweet Porridges", "Mains / Sweet Mains"],
                "recipeYield": "4 servings",
                "recipeIngredient": ["1 l milk", "100 g semolina"],
                "recipeInstructions": [{"@type": "HowToStep", "text": "Simmer."}],
            }
        ),
        encoding="utf-8",
    )
    (src / "mains" / "pasta.jsonld").write_text(
        json.dumps(
            {
                "@context": "https://schema.org",
                "@type": "Recipe",
                "identifier": "pasta",
                "name": "Spaghetti Bolognese",
                "recipeCategory": "Mains / Pasta & Noodles",
                "recipeYield": "4 servings",
                "recipeIngredient": ["400 g spaghetti"],
                "recipeInstructions": [{"@type": "HowToStep", "text": "Boil."}],
            }
        ),
        encoding="utf-8",
    )

    out_en = tmp_path / "html_en"
    Sphinx(src, src, out_en, tmp_path / "dt_en", buildername="html").build(force_all=True)
    idx_html = (out_en / "index.html").read_text(encoding="utf-8")
    assert '<optgroup label="Mains">' in idx_html
    assert '<option value="mains">All Mains</option>' in idx_html
    assert '<option value="mains / pasta &amp; noodles">Pasta &amp; Noodles</option>' in idx_html
    assert '<option value="mains / sweet mains">Sweet Mains</option>' in idx_html
    assert 'data-course="desserts"' in idx_html
    assert 'data-courses="desserts|desserts / puddings &amp; sweet porridges|mains|mains / sweet mains"' in idx_html

    mains_html = (out_en / "mains" / "index.html").read_text(encoding="utf-8")
    assert "data-saffron-subcat-bar" in mains_html
    assert 'data-saffron-subcat-section="pasta &amp; noodles"' in mains_html
    assert 'data-saffron-subcat-section="sweet mains"' in mains_html
    assert "Fish &amp; Seafood" not in mains_html  # empty subcategory stays hidden

    # DE build translates optgroup labels and section headings cleanly
    out_de = tmp_path / "html_de"
    Sphinx(src, src, out_de, tmp_path / "dt_de", buildername="html", confoverrides={"language": "de"}).build(force_all=True)
    de_mains = (out_de / "mains" / "index.html").read_text(encoding="utf-8")
    assert "Pasta &amp; Nudeln" in de_mains
    assert "Süße Hauptgerichte" in de_mains
    de_idx = (out_de / "index.html").read_text(encoding="utf-8")
    assert '<optgroup label="Hauptgerichte">' in de_idx
    assert '<option value="mains">Alle Hauptgerichte</option>' in de_idx


def test_nutrition_filters_unit_and_sphinx_html(tmp_path: Path) -> None:
    from doxtr_theme_saffron.nutrition_filters import (
        DEFAULT_NUTRITION_BASIS,
        compute_nutrition_metrics,
        matches_nutrition_filters,
        nutrition_sort_key,
    )

    assert DEFAULT_NUTRITION_BASIS == "100g"

    chicken = compute_nutrition_metrics(
        {
            "per_serving": {"calories": 540, "proteinContent": 44, "carbohydrateContent": 6, "fatContent": 37, "fiberContent": 2},
            "per_100g": {"calories": 222, "proteinContent": 15.8, "carbohydrateContent": 2.4, "fatContent": 16.5, "fiberContent": 0.4},
        }
    )
    bread = compute_nutrition_metrics(
        {
            "per_serving": {"calories": 1764, "proteinContent": 64.9, "carbohydrateContent": 344.1, "fatContent": 8.9, "fiberContent": 27.8},
            "per_100g": {"calories": 194, "proteinContent": 7.2, "carbohydrateContent": 37.9, "fatContent": 1.0, "fiberContent": 3.1},
        }
    )
    cookies = compute_nutrition_metrics(
        {
            "per_serving": {"calories": 201, "proteinContent": 2.0, "carbohydrateContent": 31.0, "fatContent": 7.8, "fiberContent": 0.6},
            "per_100g": {"calories": 414, "proteinContent": 4.2, "carbohydrateContent": 63.9, "fatContent": 16.1, "fiberContent": 1.2},
        }
    )
    soup = compute_nutrition_metrics(
        {
            "per_serving": {"calories": 290, "proteinContent": 6.0, "carbohydrateContent": 31.0, "fatContent": 17.0, "fiberContent": 6.9},
            "per_100g": {"calories": 65, "proteinContent": 1.4, "carbohydrateContent": 7.3, "fatContent": 3.9, "fiberContent": 1.2},
        }
    )
    watery_protein = compute_nutrition_metrics(
        {
            "per_serving": {"calories": 460, "proteinContent": 21.0, "carbohydrateContent": 48.0, "fatContent": 24.0, "fiberContent": 8.0},
            "per_100g": {"calories": 127.4, "proteinContent": 6.4, "carbohydrateContent": 12.0, "fatContent": 6.6, "fiberContent": 2.4},
        }
    )
    legacy_srv_only = compute_nutrition_metrics(
        {
            "per_serving": {"calories": 350, "proteinContent": 30.0, "carbohydrateContent": 10.0, "fatContent": 20.0, "fiberContent": 6.0},
        }
    )
    missing = compute_nutrition_metrics({})

    assert "high-protein" in chicken["presets"]
    assert "low-carb" in chicken["presets"]
    assert "high-protein" not in bread["presets"]
    assert "high-carb" in bread["presets"]
    assert "low-fat" in bread["presets"]
    assert "high-fiber" in bread["presets"]
    assert "high-carb" in cookies["presets"]
    assert "low-calorie" not in cookies["presets"]
    assert "low-calorie" in soup["presets"]
    assert "low-carb" in soup["presets"]
    assert "high-fiber" not in soup["presets"]
    # Watery dish with 20% kcal from protein but only 6.4 g/100g must NOT be high-protein
    assert "high-protein" not in watery_protein["presets"]
    assert "high-fiber" not in watery_protein["presets"]
    # Legacy per-serving-only recipe falls back cleanly to macro % / serving rules
    assert "high-protein" in legacy_srv_only["presets"]
    assert "low-carb" in legacy_srv_only["presets"]

    assert matches_nutrition_filters(chicken, presets=["high-protein", "low-carb"]) is True
    assert matches_nutrition_filters(bread, presets=["high-protein"]) is False
    # Default basis is per-100g so bread (64.9 g/srv, 7.2 g/100g) does NOT match min_protein=10
    assert matches_nutrition_filters(bread, min_protein=10) is False
    assert matches_nutrition_filters(chicken, min_protein=10) is True
    assert matches_nutrition_filters(bread, basis="serving", min_protein=50) is True
    assert matches_nutrition_filters(chicken, basis="100g", min_protein=12, max_carbs=5) is True
    assert matches_nutrition_filters(missing, basis="serving", max_calories=500) is False

    # Per-100g sorting; fallback ranks after per-100g; missing always sorts last
    assert nutrition_sort_key(chicken, "protein_desc") < nutrition_sort_key(bread, "protein_desc")
    assert nutrition_sort_key(bread, "protein_desc") < nutrition_sort_key(legacy_srv_only, "protein_desc")
    assert nutrition_sort_key(legacy_srv_only, "protein_desc") < nutrition_sort_key(missing, "protein_desc")
    assert nutrition_sort_key(soup, "protein_asc") < nutrition_sort_key(cookies, "protein_asc")
    assert nutrition_sort_key(cookies, "protein_asc") < nutrition_sort_key(missing, "protein_asc")
    assert nutrition_sort_key(cookies, "carbs_desc") < nutrition_sort_key(bread, "carbs_desc")
    assert nutrition_sort_key(soup, "calories_asc") < nutrition_sort_key(cookies, "calories_asc")
    assert nutrition_sort_key(cookies, "calories_asc") < nutrition_sort_key(missing, "calories_asc")

    # End-to-end Sphinx build checks enriched catalog.json, mixed-unit scaling & finder markup
    src = tmp_path / "src_nutr"
    src.mkdir()
    (src / "conf.py").write_text(
        'project = "Nutr Test"\nextensions = ["doxtr_theme_saffron"]\n'
        'doxtr_theme_saffron_export_catalog_api = True\n',
        encoding="utf-8",
    )
    (src / "index.rst").write_text(
        "Nutr Test\n=========\n\n.. toctree::\n   :hidden:\n\n   chicken\n   bread\n\n.. recipe-index::\n   :title: Explore\n",
        encoding="utf-8",
    )
    (src / "chicken.jsonld").write_text(
        json.dumps(
            {
                "@context": "https://schema.org",
                "@type": "Recipe",
                "identifier": "roast-chicken",
                "name": "Roast Chicken",
                "recipeCategory": "Mains / Meat & Poultry",
                "recipeYield": "4 servings",
                "recipeIngredient": ["1 kg chicken breast", "15 ml olive oil"],
                "recipeInstructions": [{"@type": "HowToStep", "text": "Roast."}],
            }
        ),
        encoding="utf-8",
    )
    # Mixed manual/auto unit fixture (slice kcal declared vs 2 loaves recipeYield)
    (src / "bread.jsonld").write_text(
        json.dumps(
            {
                "@context": "https://schema.org",
                "@type": "Recipe",
                "identifier": "sourdough-test",
                "name": "Sourdough Loaf",
                "recipeCategory": "Bread & Baking / Sourdough & Hearth Breads",
                "recipeYield": "2 loaves",
                "recipeIngredient": ["1 kg bread flour", "700 ml water", "20 g salt"],
                "recipeInstructions": [{"@type": "HowToStep", "text": "Bake."}],
                "nutrition": {
                    "@type": "NutritionInformation",
                    "calories": "195 kcal",
                    "proteinContent": "7 g",
                    "carbohydrateContent": "39 g",
                    "fatContent": "1 g",
                },
            }
        ),
        encoding="utf-8",
    )

    out_dir = tmp_path / "html_nutr"
    Sphinx(src, src, out_dir, tmp_path / "dt_nutr", buildername="html").build(force_all=True)
    html = (out_dir / "index.html").read_text(encoding="utf-8")
    assert "saffron-finder-nutrition" in html
    assert "data-saffron-filter-nutrition=\"high-protein\"" in html
    assert "saffron-finder-nutr-custom" in html
    assert '<optgroup label="Nutrition (per 100 g)">' in html
    assert '<option value="100g" selected>' in html
    assert 'value="protein_desc"' in html
    assert "data-protein-pct=" in html
    assert "data-nutrition-presets=" in html
    assert "saffron-card-macros" in html
    assert "kcal/100g" in html
    assert "saffron-macro-basis" in html
    assert ">/100g<" in html

    catalog = json.loads((out_dir / "api" / "v1" / "catalog.json").read_text(encoding="utf-8"))
    by_id = {r["id"]: r for r in catalog["recipes"]}
    ch_sum = by_id["roast-chicken"]["nutrition_summary"]
    assert ch_sum["per_100g"]["proteinContent"] > 15
    assert "high-protein" in ch_sum["presets"]
    assert "low-carb" in ch_sum["presets"]
    assert ch_sum["macro_pct"]["protein"] >= 50

    br_sum = by_id["sourdough-test"]["nutrition_summary"]
    assert br_sum["per_100g"]["carbohydrateContent"] > 30
    assert br_sum["per_serving"]["calories"] == 195
    # Backfilled fiber must be scaled down to slice magnitude, not full-loaf ~20g
    assert br_sum["per_serving"]["fiberContent"] < 5.0
    assert "high-protein" not in br_sum["presets"]
    assert "high-carb" in br_sum["presets"]


def test_multilingual_jsonld_preserves_canonical_english_and_search_precision(tmp_path: Path) -> None:
    from doxtr_theme_saffron.i18n import (
        build_recipe_search_terms,
        derive_concept_terms,
        query_matches_haystack,
    )

    src = tmp_path / "src_mt"
    (src / "bread").mkdir(parents=True)
    (src / "locales" / "mt" / "recipes").mkdir(parents=True)
    (src / "locales" / "de" / "recipes").mkdir(parents=True)
    (src / "conf.py").write_text(
        'project = "MtTest"\n'
        'language = "mt"\n'
        'extensions = ["doxtr_theme_saffron"]\n'
        'doxtr_theme_saffron_export_catalog_api = True\n'
        'doxtr_theme_saffron_export_jsonld = True\n',
        encoding="utf-8",
    )
    (src / "index.rst").write_text(
        "MtTest\n======\n\n.. toctree::\n\n   bread/baslerbrot\n",
        encoding="utf-8",
    )
    (src / "bread" / "baslerbrot.jsonld").write_text(
        json.dumps(
            {
                "@context": "https://schema.org",
                "@type": "Recipe",
                "identifier": "baslerbrot",
                "inLanguage": "en",
                "name": "Baslerbrot",
                "description": "Swiss wheat bread with an open crumb.",
                "recipeYield": "2 loaves",
                "recipeCategory": "Bread & Baking / Regional & Traditional Breads",
                "recipeCuisine": "Swiss",
                "recipeIngredient": ["1 kg Swiss wheat flour", "750 ml water", "22 g salt"],
                "recipeInstructions": [{"@type": "HowToStep", "text": "Bake for 45 min."}],
            }
        ),
        encoding="utf-8",
    )
    (src / "locales" / "mt" / "recipes" / "baslerbrot.json").write_text(
        json.dumps(
            {
                "localizedName": "Ħobż ta' Basel",
                "description": "Speċjalità Żvizzera minn Basel bil-qoxra iqarmeċ.",
                "recipeYield": "2 ħobżiet",
                "recipeCategory": "Ħobż u Ħami",
                "recipeCuisine": "Żvizzeru",
                "recipeIngredient": ["1 kg dqiq Żvizzeru", "750 ml ilma", "22 g melħ"],
                "recipeInstructions": [{"@type": "HowToStep", "text": "Aħmi għal 45 min."}],
            }
        ),
        encoding="utf-8",
    )
    (src / "locales" / "de" / "recipes" / "baslerbrot.json").write_text(
        json.dumps(
            {
                "localizedName": "Baslerbrot",
                "description": "Schweizer Ruchmehlbrot mit offener Krume.",
                "recipeYield": "2 Laibe",
                "recipeCategory": "Brot & Backen",
                "recipeCuisine": "Schweizerisch",
                "recipeIngredient": ["1 kg Ruchmehl", "750 ml Wasser", "22 g Salz"],
                "recipeInstructions": [{"@type": "HowToStep", "text": "45 Minuten backen."}],
            }
        ),
        encoding="utf-8",
    )
    out = tmp_path / "html_mt"
    Sphinx(src, src, out, tmp_path / "dt_mt", buildername="html").build(force_all=True)

    page = (out / "bread" / "baslerbrot.html").read_text(encoding="utf-8")
    assert "Speċjalità Żvizzera minn Basel" in page
    assert "dqiq Żvizzeru" in page

    exported = json.loads((out / "_static" / "recipes" / "baslerbrot.jsonld").read_text(encoding="utf-8"))
    assert exported["inLanguage"] == "en"
    assert exported["description"] == "Swiss wheat bread with an open crumb."
    assert exported["recipeIngredient"] == ["1 kg Swiss wheat flour", "750 ml water", "22 g salt"]
    assert exported["recipeInstructions"][0]["text"] == "Bake for 45 min."
    props = {p["name"]: p["value"] for p in exported.get("additionalProperty", [])}
    trans = json.loads(props["translations"])
    assert "mt" in trans and "de" in trans
    assert trans["mt"]["description"].startswith("Speċjalità Żvizzera")

    # Search precision regressions
    assert not query_matches_haystack("spaghetti", "Baslerbrot pâte lisse impasto l-għaġina")
    assert not query_matches_haystack("spaghetti", "Country Sourdough Boule pasta madre ħmira")
    assert not query_matches_haystack("spaghetti", "Hildabrötchen Galletas y bizcochos")
    assert not query_matches_haystack("pasta", "Country Sourdough Boule " + " ".join(derive_concept_terms("pasta madre")))
    assert not query_matches_haystack("pasta", "Hildabrötchen Galletas y bizcochos")
    assert query_matches_haystack("spaghetti", "Spaghetti Bolognese")
    assert query_matches_haystack("espaguetis", "Spaghetti Bolognese")
    assert query_matches_haystack("spagetti", "Spaghetti Bolognese")
    assert not query_matches_haystack("risotto", "Miso Eggplant Bowl rice reis riz")
    assert not query_matches_haystack("risotto", "Country Sourdough rice flour")
    assert query_matches_haystack("risotto", "Risotto alla Milanese")
    assert not query_matches_haystack("soup", "2 c. à soupe huile d'olive")
    assert not query_matches_haystack("salad", "1,5 l acqua salata")
    assert not query_matches_haystack("salad", "Uova e padellate salate")
    assert not query_matches_haystack("salad", "Huevos y sartenes saladas")
    assert not query_matches_haystack("sourdough", "2 boules burrata fraîche")
    assert not query_matches_haystack("sourdough", "45 g ħmira friska")
    assert not query_matches_haystack("bread", "sheet pan roasted chicken")
    assert not query_matches_haystack("bread", "shortbread cookies")
    assert query_matches_haystack("Brot", "Baslerbrot")
    assert query_matches_haystack("bread", "Ħobż tal-Malti")
    assert query_matches_haystack("hobz", "Baslerbrot")
    # Subcategory-scoped search_terms must not leak composite parent "Soups & Salads"
    soup_terms = build_recipe_search_terms(
        title="Butternut Squash Velouté",
        courses=["Soups & Salads / Creamy & Blended Soups"],
        translations={"de": {"recipeCategory": "Suppen & Salate"}, "fr": {"recipeCategory": "Soupes & Salades"}},
    )
    assert not query_matches_haystack("salad", " ".join(soup_terms))
    assert query_matches_haystack("soup", " ".join(soup_terms))
    cookie_terms = build_recipe_search_terms(
        title="Hildabrötchen",
        courses=["Bread & Baking / Cookies & Biscuits"],
        translations={"es": {"recipeCategory": "Pan y horneado"}, "de": {"recipeCategory": "Brot & Backen"}},
    )
    assert not query_matches_haystack("bread", " ".join(cookie_terms))
    assert not query_matches_haystack("pasta", " ".join(cookie_terms))
    assert query_matches_haystack("cookie", " ".join(cookie_terms))


def test_option_a_subcategories_and_auto_categorization() -> None:
    """Option A Mains subcategories, 6-language i18n, thesaurus, and auto-categorizer."""
    from doxtr_theme_saffron.i18n import SUPPORTED_LANGUAGES, load_thesaurus, translate_enum_value
    from doxtr_theme_saffron.recipe_io import clean_schema_recipe
    from doxtr_theme_saffron.schema_recipe import (
        CANONICAL_CATEGORY_TREE,
        apply_auto_categories,
        infer_recipe_categories,
        split_category_path,
    )

    mains_entry = next(entry for entry in CANONICAL_CATEGORY_TREE if entry[0] == "mains")
    assert "Pizza & Flammkuchen" in mains_entry[2]
    assert "Raclette & Table Sharing" in mains_entry[2]
    # Alias normalization avoids internal commas
    assert split_category_path("Mains / Raclette, Fondue & Table Sharing") == (
        "Mains",
        "Raclette & Table Sharing",
    )
    assert split_category_path("Mains / Raclette & Fondue") == (
        "Mains",
        "Raclette & Table Sharing",
    )
    assert split_category_path("Mains / Pizza, Flammkuchen & Flatbreads") == (
        "Mains",
        "Pizza & Flammkuchen",
    )

    # All 6 languages translate both new subcategories without falling back to empty
    expected_de = {
        "Pizza & Flammkuchen": "Pizza & Flammkuchen",
        "Raclette & Table Sharing": "Raclette & Partygerichte",
    }
    for sub in ("Pizza & Flammkuchen", "Raclette & Table Sharing"):
        for lang in SUPPORTED_LANGUAGES:
            tr = translate_enum_value(lang, "subcategories", sub)
            assert tr and tr.strip(), f"missing {lang} translation for {sub}"
            if lang != "en" and sub == "Raclette & Table Sharing":
                assert tr != sub
        assert translate_enum_value("de", "subcategories", sub) == expected_de[sub]

    # Culinary thesaurus includes pizza, flammkuchen, raclette, fondue concepts
    thes = load_thesaurus()
    for concept in ("pizza", "flammkuchen", "raclette", "fondue"):
        assert concept in thes and thes[concept]

    # Raclette
    assert infer_recipe_categories(
        {
            "name": "Klassisches Raclette",
            "recipeIngredient": ["800 g Raclettekäse", "1 kg Kartoffeln", "Essiggurken"],
        }
    ) == ["Mains / Raclette & Table Sharing"]

    # Pizza Raclette -> both new subcategories
    pizza_raclette = infer_recipe_categories(
        {
            "name": "Pizza Raclette",
            "description": "Geselliges Pfännchen-Essen mit Pizzateig und geschmolzenem Raclettekäse.",
            "recipeIngredient": ["1 Pizzateig", "300 g Raclettekäse", "Tomatensauce"],
        }
    )
    assert set(pizza_raclette) == {
        "Mains / Pizza & Flammkuchen",
        "Mains / Raclette & Table Sharing",
    }

    # Elsässer Flammkuchen / Tarte Flambée
    assert infer_recipe_categories(
        {
            "name": "Elsässer Flammkuchen (Tarte Flambée)",
            "recipeIngredient": ["250 g Mehl", "200 g Crème fraîche", "Speck", "Zwiebeln"],
        }
    ) == ["Mains / Pizza & Flammkuchen"]

    # Käsefondue
    assert infer_recipe_categories(
        {
            "name": "Schweizer Käsefondue",
            "recipeIngredient": ["400 g Gruyère", "400 g Vacherin", "300 ml Weisswein"],
        }
    ) == ["Mains / Raclette & Table Sharing"]

    # Spaghetti Carbonara preserves "Dinner" in keywords
    carbonara = clean_schema_recipe(
        {
            "name": "Spaghetti Carbonara",
            "recipeCategory": "Dinner",
            "recipeIngredient": ["400 g Spaghetti", "150 g Guanciale", "4 Eier", "Pecorino"],
        }
    )
    assert carbonara["recipeCategory"] == "Mains / Pasta & Noodles"
    assert "Dinner" in carbonara["keywords"]

    # Kürbissuppe (Suppe)
    assert infer_recipe_categories(
        {
            "name": "Kürbissuppe",
            "recipeCategory": "Suppe",
            "recipeIngredient": ["800 g Hokkaido", "200 ml Sahne", "1 Zwiebel"],
            "recipeInstructions": "Kürbis kochen und fein pürieren.",
        }
    ) == ["Soups & Salads / Creamy & Blended Soups"]

    # Baslerbrot (Brot)
    assert infer_recipe_categories(
        {
            "name": "Baslerbrot",
            "recipeCategory": "Brot",
            "recipeIngredient": ["500 g Ruchmehl", "380 ml Wasser", "10 g Salz", "Hefe"],
        }
    ) == ["Bread & Baking / Regional & Traditional Breads"]

    # Hildabrötchen (Backen) prefers Bread & Baking / Cookies & Biscuits
    assert infer_recipe_categories(
        {
            "name": "Hildabrötchen",
            "recipeCategory": "Backen",
            "recipeIngredient": ["750 g Mehl", "375 g Butter", "315 g Zucker", "Quittengelee"],
            "recipeInstructions": "Alle Zutaten zu einem Teig verkneten, ausstechen und in eine Keksdose legen.",
        }
    ) == ["Bread & Baking / Cookies & Biscuits"]

    # Already-canonical OpenRecipe JSON-LD is preserved unchanged
    canonical = {
        "name": "Grießbrei",
        "recipeCategory": ["Desserts / Puddings & Sweet Porridges", "Mains / Sweet Mains"],
    }
    assert apply_auto_categories(canonical)["recipeCategory"] == [
        "Desserts / Puddings & Sweet Porridges",
        "Mains / Sweet Mains",
    ]

    # auto_categorize=False leaves recipeCategory untouched
    raw_untouched = clean_schema_recipe(
        {"name": "Pizza Margherita", "recipeCategory": "Weeknight Dinner"},
        auto_categorize=False,
    )
    assert raw_untouched["recipeCategory"] == "Weeknight Dinner"


