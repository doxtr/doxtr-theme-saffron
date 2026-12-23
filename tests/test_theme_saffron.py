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
    parse_duration_minutes,
    parse_duration_seconds,
    parse_ingredient_line,
    parse_ingredients_lines,
    parse_number,
    parse_quantity,
    parse_servings,
    parse_temperature,
    scale_recipe_ingredients,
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
