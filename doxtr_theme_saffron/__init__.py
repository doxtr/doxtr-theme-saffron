"""
Doxtr Brand Theme — Saffron.

Warm editorial culinary & food-blog theme suite across HTML5, EPUB3, LuaLaTeX
PDF, Confluence, Hugo, and plain text, featuring structured recipe directives
and universal any-field live quantity recalculation.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from doxtr_theme_core import (
    BrandConfig,
    ColorPalette,
    FontSpec,
    ThemeSpec,
    add_config_value_if_missing,
    register_brand_theme,
    setup_brand_theme,
)

from .directives import collect_all_recipes, register_saffron_directives
from .jsonld_parser import JsonLdRecipeParser, find_rst_referenced_jsonld
from .recipe_io import fork_recipe, import_recipe
from .nutrition_db import (
    DEFAULT_NUTRITION_FIELDS,
    NutritionLookupEngine,
    compute_recipe_nutrition_from_ingredients,
    load_bundled_ingredients,
)
from .nutrition_filters import (
    DEFAULT_NUTRITION_BASIS,
    NUTRITION_PRESETS,
    NUTRITION_PRESET_KEYS,
    NUTRITION_SORT_MODES,
    active_macro_for_state,
    compute_nutrition_metrics,
    matches_nutrition_filters,
    nutrition_sort_key,
)
from .schema_recipe import (
    CANONICAL_CATEGORY_TREE,
    SCHEMA_ORG_RECIPE_URL,
    apply_auto_categories,
    category_match_keys,
    detect_recipe_format,
    infer_recipe_categories,
    load_schema_recipe,
    normalize_recipe_categories,
    saffron_to_schema_jsonld,
    schema_to_saffron_model,
    serialize_schema_rdf,
    split_category_path,
)

__version__ = "0.13.0"

PACKAGE_DIR = Path(__file__).resolve().parent
ASSETS_DIR = PACKAGE_DIR / "assets"
FONTS_DIR = PACKAGE_DIR / "fonts"

# ---------------------------------------------------------------------------
# Saffron Culinary Color Constants (Light — Warm Parchment & Terracotta)
# Verified WCAG AA (>= 4.5:1 across page, surface, and surface_alt)
# ---------------------------------------------------------------------------
SAFFRON_PAGE_LIGHT = "#FCF9F4"
SAFFRON_SURFACE_LIGHT = "#F4EFE6"
SAFFRON_SURFACE_ALT_LIGHT = "#EAE2D4"
SAFFRON_BORDER_LIGHT = "#D6CBB8"
SAFFRON_TEXT_LIGHT = "#241C15"
SAFFRON_MUTED_LIGHT = "#594C3F"
SAFFRON_CODE_BG_LIGHT = "#F2ECE1"
SAFFRON_CODE_FG_LIGHT = "#2B2118"

SAFFRON_PRIMARY_LIGHT = "#A83B1A"    # Terracotta
SAFFRON_SECONDARY_LIGHT = "#365B3B"  # Herb Olive
SAFFRON_ACCENT_LIGHT = "#8C5300"     # Deep Saffron Amber
SAFFRON_INFO_LIGHT = "#255A70"       # Cast-Iron Slate Blue
SAFFRON_SUCCESS_LIGHT = "#2B663E"    # Basil Green
SAFFRON_WARNING_LIGHT = "#8A4F00"    # Toasted Turmeric
SAFFRON_DANGER_LIGHT = "#A62626"     # Cayenne Red
SAFFRON_LINK_LIGHT = "#9A3412"       # Burnt Paprika

# ---------------------------------------------------------------------------
# Saffron Culinary Color Constants (Dark — Cast-Iron Espresso & Coral)
# Verified WCAG AA (>= 4.5:1 across page, surface, and surface_alt)
# ---------------------------------------------------------------------------
SAFFRON_PAGE_DARK = "#171310"
SAFFRON_SURFACE_DARK = "#211B16"
SAFFRON_SURFACE_ALT_DARK = "#2C241D"
SAFFRON_BORDER_DARK = "#44382E"
SAFFRON_TEXT_DARK = "#F5EFE6"
SAFFRON_MUTED_DARK = "#C4B6A4"
SAFFRON_CODE_BG_DARK = "#1D1713"
SAFFRON_CODE_FG_DARK = "#F0E8DC"

SAFFRON_PRIMARY_DARK = "#F08A5D"     # Warm Terracotta Coral
SAFFRON_SECONDARY_DARK = "#8EC995"   # Luminous Sage
SAFFRON_ACCENT_DARK = "#F2BE54"      # Saffron Gold
SAFFRON_INFO_DARK = "#7EC4DC"        # Ceramic Blue
SAFFRON_SUCCESS_DARK = "#7ED497"     # Fresh Herb
SAFFRON_WARNING_DARK = "#F5B951"     # Honey Amber
SAFFRON_DANGER_DARK = "#F58484"      # Soft Chili
SAFFRON_LINK_DARK = "#F49D74"        # Apricot Link

SAFFRON_LIGHT_PALETTE = ColorPalette(
    primary=SAFFRON_PRIMARY_LIGHT,
    secondary=SAFFRON_SECONDARY_LIGHT,
    info=SAFFRON_INFO_LIGHT,
    success=SAFFRON_SUCCESS_LIGHT,
    warning=SAFFRON_WARNING_LIGHT,
    danger=SAFFRON_DANGER_LIGHT,
    page=SAFFRON_PAGE_LIGHT,
    text=SAFFRON_TEXT_LIGHT,
    text_muted=SAFFRON_MUTED_LIGHT,
    surface=SAFFRON_SURFACE_LIGHT,
    surface_alt=SAFFRON_SURFACE_ALT_LIGHT,
    border=SAFFRON_BORDER_LIGHT,
    accent=SAFFRON_ACCENT_LIGHT,
    extra={
        "link": SAFFRON_LINK_LIGHT,
        "code_bg": SAFFRON_CODE_BG_LIGHT,
        "code_fg": SAFFRON_CODE_FG_LIGHT,
        "terracotta": SAFFRON_PRIMARY_LIGHT,
        "olive": SAFFRON_SECONDARY_LIGHT,
        "saffron": SAFFRON_ACCENT_LIGHT,
    },
)

SAFFRON_DARK_PALETTE = ColorPalette(
    primary=SAFFRON_PRIMARY_DARK,
    secondary=SAFFRON_SECONDARY_DARK,
    info=SAFFRON_INFO_DARK,
    success=SAFFRON_SUCCESS_DARK,
    warning=SAFFRON_WARNING_DARK,
    danger=SAFFRON_DANGER_DARK,
    page=SAFFRON_PAGE_DARK,
    text=SAFFRON_TEXT_DARK,
    text_muted=SAFFRON_MUTED_DARK,
    surface=SAFFRON_SURFACE_DARK,
    surface_alt=SAFFRON_SURFACE_ALT_DARK,
    border=SAFFRON_BORDER_DARK,
    accent=SAFFRON_ACCENT_DARK,
    extra={
        "link": SAFFRON_LINK_DARK,
        "code_bg": SAFFRON_CODE_BG_DARK,
        "code_fg": SAFFRON_CODE_FG_DARK,
        "terracotta": SAFFRON_PRIMARY_DARK,
        "olive": SAFFRON_SECONDARY_DARK,
        "saffron": SAFFRON_ACCENT_DARK,
    },
)

SAFFRON_FONTS = FontSpec(
    main_font="Crimson Text",
    main_font_options="Ligatures=NoCommon",
    sans_font="Lato",
    sans_font_options="Scale=MatchLowercase",
    mono_font="IBM Plex Mono",
    mono_font_options="Scale=MatchLowercase",
    main_font_size="11pt",
    css_body_stack="'Lato', system-ui, -apple-system, 'Segoe UI', sans-serif",
    css_heading_stack="'Crimson Text', Georgia, 'Times New Roman', serif",
    css_mono_stack="'IBM Plex Mono', ui-monospace, 'Cascadia Mono', monospace",
    fonts_dirs=(str(FONTS_DIR),),
    registered_families={
        "Crimson Text": {
            "dir": str(FONTS_DIR),
            "upright": "CrimsonText-Regular.ttf",
            "bold": "CrimsonText-Bold.ttf",
            "italic": "CrimsonText-Italic.ttf",
            "bold_italic": "CrimsonText-BoldItalic.ttf",
            "extra_faces": [
                {"file": "CrimsonText-SemiBold.ttf", "weight": 600, "style": "normal"},
            ],
            "options": "Ligatures=NoCommon",
        },
        "Lato": {
            "dir": str(FONTS_DIR),
            "upright": "Lato-Regular.ttf",
            "bold": "Lato-Bold.ttf",
            "italic": "Lato-Italic.ttf",
            "bold_italic": "Lato-BoldItalic.ttf",
            "extra_faces": [
                {"file": "Lato-Medium.ttf", "weight": 500, "style": "normal"},
                {"file": "Lato-SemiBold.ttf", "weight": 600, "style": "normal"},
            ],
            "options": "Scale=MatchLowercase",
        },
        "IBM Plex Mono": {
            "dir": str(FONTS_DIR),
            "upright": "IBMPlexMono-Regular.ttf",
            "bold": "IBMPlexMono-Bold.ttf",
            "italic": "IBMPlexMono-Italic.ttf",
            "bold_italic": "IBMPlexMono-BoldItalic.ttf",
            "options": "Scale=MatchLowercase",
        },
    },
    heading_fonts={
        "part": "Crimson Text",
        "chapter": "Crimson Text",
        "section": "Crimson Text",
        "subsection": "Crimson Text",
        "subsubsection": "Crimson Text",
    },
)

SAFFRON_BRANDING = BrandConfig(
    name="saffron",
    display_name="Saffron",
    short_name="Saffron",
    logo_light=str(ASSETS_DIR / "saffron_logo_light.png"),
    logo_dark=str(ASSETS_DIR / "saffron_logo_dark.png"),
    favicon=str(ASSETS_DIR / "saffron_favicon.png"),
    tagline="Editorial recipes, seasonal cooking notes & live quantity scaling",
    footer_text="Doxtr Saffron Culinary Theme",
    repository_url="https://github.com/doxtr-eu/doxtr-theme-saffron",
)

# Strictly avoid THEME_SPEC_FORBIDDEN_HTML_OPTIONS (short_name, brand_name, non-empty announcement_banner)
SAFFRON_HTML_OPTIONS: dict[str, Any] = {
    "show_prev_next": True,
    "show_toc": True,
    "show_nav": True,
    "navigation_depth": 4,
    "navigation_expand": "current",
    "navigation_layout": "split",
    "color_scheme_toggle": True,
    "color_scheme_shortcut": "t",
    "show_full_width_toggle": True,
    "show_sidebar_toggles": True,
    "show_search_button": True,
    "search_shortcut": "/",
    "skip_link_label": "Skip to main recipe content",
    "repo_url": SAFFRON_BRANDING.repository_url,
    "tagline": SAFFRON_BRANDING.tagline,
    "announcement_banner": "",
}

SAFFRON_EPUB_OPTIONS: dict[str, Any] = {
    "embed_fonts": True,
    "auto_cover": True,
    "dark_images": True,
    "image_brightness_threshold": 0.62,
    "cover_style": {
        "light": {
            "background_color": SAFFRON_PAGE_LIGHT,
            "surface_color": SAFFRON_SURFACE_LIGHT,
            "accent_color": SAFFRON_PRIMARY_LIGHT,
            "secondary_color": SAFFRON_SECONDARY_LIGHT,
            "info_color": SAFFRON_ACCENT_LIGHT,
            "title_color": SAFFRON_TEXT_LIGHT,
            "muted_color": SAFFRON_MUTED_LIGHT,
            "subtitle": SAFFRON_BRANDING.tagline,
        },
        "dark": {
            "background_color": SAFFRON_PAGE_DARK,
            "surface_color": SAFFRON_SURFACE_DARK,
            "accent_color": SAFFRON_PRIMARY_DARK,
            "secondary_color": SAFFRON_SECONDARY_DARK,
            "info_color": SAFFRON_ACCENT_DARK,
            "title_color": SAFFRON_TEXT_DARK,
            "muted_color": SAFFRON_MUTED_DARK,
            "subtitle": SAFFRON_BRANDING.tagline,
        },
    },
}


def _saffron_admon(token: str) -> dict[str, str]:
    return {
        "title_background_color": f"dd:{token}",
        "title_icon_box_background_color": f"dd:{token}",
        "title_font_color": f"dd:{token}:contrast:fg:page",
        "title_icon_color": "dd:this:title_icon_box_background_color:contrast:fg:page",
        "title_font": "Lato",
        "content_background_color": "dd:surface",
        "content_background_color_nested": "dd:surface_alt",
        "content_font_color": "dd:text",
        "content_font": "Crimson Text",
    }


def _saffron_need_variant(token: str) -> dict[str, str]:
    return {
        "title_background_color": f"dd:{token}",
        "title_font_color": f"dd:{token}:contrast:fg:page",
        "title_color": f"dd:{token}:contrast:fg:page",
        "title_icon_color": f"dd:{token}:contrast:fg:page",
        "title_font": "Lato",
        "segmentation_color": f"dd:{token}",
        "metadata_background_color": "dd:surface",
        "metadata_key_color": f"dd:{token}",
        "metadata_key_font": "Lato",
        "metadata_font_color": "dd:text_muted",
        "metadata_font": "Lato",
        "content_background_color": "dd:page",
        "content_font_color": "dd:text",
        "content_font": "Crimson Text",
    }


# Strictly colors, fonts, and branding — layout geometry lives in doxtr-pdf-layout-saffron.
SAFFRON_PDF_DEFAULTS: dict[str, Any] = {
    "semantic_palette": {
        **SAFFRON_LIGHT_PALETTE.to_semantic_dict(),
        "dark": SAFFRON_DARK_PALETTE.to_semantic_dict(),
    },
    "globals": {
        "light": {
            "main_font": SAFFRON_FONTS.main_font,
            "main_font_options": SAFFRON_FONTS.main_font_options,
            "sans_font": SAFFRON_FONTS.sans_font,
            "sans_font_options": SAFFRON_FONTS.sans_font_options,
            "mono_font": SAFFRON_FONTS.mono_font,
            "mono_font_options": SAFFRON_FONTS.mono_font_options,
            "main_font_size": SAFFRON_FONTS.main_font_size,
            "footer_logo": SAFFRON_BRANDING.logo_light,
            "wcag_level": 4.5,
        },
        "dark": {
            "footer_logo": SAFFRON_BRANDING.logo_dark,
            "wcag_level": 4.5,
        },
    },
    "title_page": {
        "page_color": "dd:page",
        "title_font": "Crimson Text",
        "title_color": "dd:this:page_color:contrast:fg:text:aaa",
        "subtitle_font": "Crimson Text",
        "subtitle_color": "dd:this:page_color:contrast:fg:text_muted",
        "author_font": "Lato",
        "author_color": "dd:this:page_color:contrast:fg:primary",
        "date_font": "Lato",
        "date_color": "dd:this:page_color:contrast:fg:text_muted",
        "release_version_font": "IBM Plex Mono",
        "release_version_color": "dd:this:page_color:contrast:fg:accent",
    },
    "headings": {
        "chapter": {
            "font": "Crimson Text",
            "color": "dd:text",
            "line_color": "dd:primary",
            "number_font": "Lato",
            "number_color": "dd:primary",
        },
        "section": {
            "font": "Crimson Text",
            "color": "dd:primary",
            "number_font": "Lato",
            "number_color": "dd:accent",
        },
        "subsection": {
            "font": "Crimson Text",
            "color": "dd:text",
            "number_font": "Lato",
            "number_color": "dd:secondary",
        },
        "subsubsection": {
            "font": "Lato",
            "color": "dd:text_muted",
            "number_font": "Lato",
            "number_color": "dd:text_muted",
        },
    },
    "parts": {
        "font": "Crimson Text",
        "color": "dd:primary",
        "number_font": "Lato",
        "number_color": "dd:accent",
        "number_part_font": "Lato",
        "number_part_color": "dd:text_muted",
        "number_number_font": "Crimson Text",
        "number_number_color": "dd:accent",
    },
    "epigraphs": {
        "font": "Crimson Text",
        "color": "dd:text_muted",
        "author_font": "Lato",
        "author_color": "dd:primary",
    },
    "draft": {
        "color": "dd:border",
        "font": "IBM Plex Mono",
    },
    "admonitions": {
        "generic": _saffron_admon("primary"),
        "note": _saffron_admon("info"),
        "tip": _saffron_admon("success"),
        "hint": _saffron_admon("secondary"),
        "important": _saffron_admon("primary"),
        "warning": _saffron_admon("warning"),
        "caution": _saffron_admon("accent"),
        "danger": _saffron_admon("danger"),
        "error": _saffron_admon("danger"),
        "attention": _saffron_admon("warning"),
        "seealso": _saffron_admon("secondary"),
    },
    "tables": {
        "generic": {
            "title_background_fade_mask_color": "dd:page",
            "header_background_color": "dd:surface_alt",
            "header_font_color": "dd:text",
            "header_font": "Lato",
            "row_color_odd": "dd:surface",
            "row_color_even": "dd:page",
            "title_background_color": "dd:primary",
            "title_font_color": "dd:primary:contrast:fg:page",
            "title_font": "Lato",
        },
    },
    "figures": {
        "generic": {
            "caption_background_color": "dd:page",
            "caption_font_color": "dd:text_muted",
            "caption_font": "Crimson Text",
        },
    },
    "code": {
        "generic": {
            "title_background_color": "dd:surface_alt",
            "title_font_color": "dd:text",
            "title_font": "Lato",
            "icon_color": "dd:primary",
            "content_background_color": "dd:code_bg",
            "content_font_color": "dd:code_fg",
            "content_font": "IBM Plex Mono",
            "border_color": "dd:border",
        },
    },
    "containers": {
        "default": {
            "title_font": "Crimson Text",
            "title_color": "dd:primary",
            "title_font_color": "dd:primary:contrast:fg:page",
            "title_icon_color": "dd:primary:contrast:fg:page",
            "content_font": "Crimson Text",
            "content_font_color": "dd:text",
            "content_background_color": "dd:surface",
        },
    },
    "needs": {
        "generic": _saffron_need_variant("primary"),
        "req": _saffron_need_variant("secondary"),
        "spec": _saffron_need_variant("info"),
        "decision": _saffron_need_variant("success"),
        "risk": _saffron_need_variant("danger"),
    },
    "sidebar": {
        "border_color": "dd:border",
        "title_font": "Lato",
        "title_background_color": "dd:primary",
        "title_font_color": "dd:primary:contrast:fg:page",
        "title_icon_color": "dd:primary:contrast:fg:page",
        "subtitle_font": "Lato",
        "subtitle_font_color": "dd:primary",
        "content_font": "Crimson Text",
        "content_font_color": "dd:text",
        "content_background_color": "dd:surface",
    },
    "highlights": {
        "title_font": "Lato",
        "title_font_color": "dd:primary",
        "border_color": "dd:accent",
        "content_font": "Crimson Text",
        "content_font_color": "dd:text",
        "content_background_color": "dd:surface",
    },
    "todo": {
        "title_font": "Lato",
        "title_font_color": "dd:warning:contrast:fg:page",
        "title_background_color": "dd:warning",
        "content_font": "Crimson Text",
        "content_font_color": "dd:text",
        "content_background_color": "dd:surface",
    },
    "topic": {
        "title_font": "Crimson Text",
        "title_font_color": "dd:primary:contrast:fg:page",
        "title_icon_color": "dd:primary:contrast:fg:page",
        "title_background_color": "dd:primary",
        "border_color": "dd:border",
        "bottom_frame_color": "dd:primary",
        "cutaway_fill_color": "dd:page",
        "content_font": "Crimson Text",
        "content_font_color": "dd:text",
        "content_background_color": "dd:surface",
    },
    "contents": {
        "title_font": "Crimson Text",
        "title_font_color": "dd:primary:contrast:fg:page",
        "title_icon_color": "dd:primary:contrast:fg:page",
        "title_background_color": "dd:primary",
        "border_color": "dd:border",
        "bottom_frame_color": "dd:primary",
        "cutaway_fill_color": "dd:page",
        "content_font": "Crimson Text",
        "content_font_color": "dd:text",
        "content_background_color": "dd:surface",
    },
    "toc": {
        "title_font": "Crimson Text",
        "title_color": "dd:text",
        "chapter_font": "Lato",
        "chapter_color": "dd:text",
        "section_font": "Lato",
        "section_color": "dd:text",
        "subsection_font": "Lato",
        "subsection_color": "dd:text_muted",
        "dot_leader_color": "dd:border",
        "page_number_font": "IBM Plex Mono",
        "page_number_color": "dd:primary",
    },
    "links": {
        "inner_color": "dd:link",
        "outer_color": "dd:primary",
    },
}

SAFFRON_SWIFT_OPTIONS: dict[str, Any] = {
    "accent_color": SAFFRON_PRIMARY_LIGHT,
    "secondary_accent": SAFFRON_SECONDARY_LIGHT,
    "background_light": SAFFRON_PAGE_LIGHT,
    "background_dark": SAFFRON_PAGE_DARK,
    "surface_light": SAFFRON_SURFACE_LIGHT,
    "surface_dark": SAFFRON_SURFACE_DARK,
    "text_light": SAFFRON_TEXT_LIGHT,
    "text_dark": SAFFRON_TEXT_DARK,
    "font_body": SAFFRON_FONTS.sans_font,
    "font_heading": SAFFRON_FONTS.main_font,
    "font_mono": SAFFRON_FONTS.mono_font,
}

SAFFRON_AI_GUIDANCE = (
    "Doxtr Saffron is a warm editorial culinary & recipe theme suite across HTML5, "
    "LuaLaTeX PDF, EPUB3, Confluence, Hugo, and plain text. Light mode pairs warm "
    f"parchment ({SAFFRON_PAGE_LIGHT}) and linen surfaces ({SAFFRON_SURFACE_LIGHT}) "
    f"with terracotta ({SAFFRON_PRIMARY_LIGHT}), herb olive ({SAFFRON_SECONDARY_LIGHT}), "
    f"and deep saffron amber ({SAFFRON_ACCENT_LIGHT}); dark mode uses cast-iron espresso "
    f"({SAFFRON_PAGE_DARK} / {SAFFRON_SURFACE_DARK}) with coral terracotta ({SAFFRON_PRIMARY_DARK}), "
    f"sage ({SAFFRON_SECONDARY_DARK}), and saffron gold ({SAFFRON_ACCENT_DARK}). Typography pairs "
    "Crimson Text for editorial headings/display with Lato for body/UI and IBM Plex Mono for "
    "tabular quantities and timings, all WCAG AA verified (>= 4.5:1). Author recipes using "
    ".. recipe::, .. ingredients::, .. steps::, .. equipment::, .. nutrition::, .. recipe-note::, "
    ".. recipe-index::, and inline :qty: / :timer: roles."
)

SAFFRON_THEME_SPEC = ThemeSpec(
    name="saffron",
    default_layout="saffron",
    light=SAFFRON_LIGHT_PALETTE,
    dark=SAFFRON_DARK_PALETTE,
    fonts=SAFFRON_FONTS,
    branding=SAFFRON_BRANDING,
    dark_strategy="auto",
    wcag_level=4.5,
    ai_guidance=SAFFRON_AI_GUIDANCE,
    html_options=SAFFRON_HTML_OPTIONS,
    pdf_defaults=SAFFRON_PDF_DEFAULTS,
    epub_options=SAFFRON_EPUB_OPTIONS,
    swift_options=SAFFRON_SWIFT_OPTIONS,
    pygments_style="friendly",
    pygments_dark_style="monokai",
)

register_brand_theme(SAFFRON_THEME_SPEC)


def _on_config_inited_saffron(app: Any, config: Any) -> None:
    raw = getattr(config, "_raw_config", None) or {}
    show_logo = bool(getattr(config, "doxtr_theme_saffron_show_logo", True))
    if not show_logo:
        if "html_logo" not in raw:
            config.html_logo = None
        if "latex_logo" not in raw:
            config.latex_logo = None
        globals_cfg = dict(getattr(config, "doxtr_globals", None) or {})
        for mode_key in ("light", "dark"):
            mode_cfg = dict(globals_cfg.get(mode_key) or {})
            mode_cfg["footer_logo"] = ""
            globals_cfg[mode_key] = mode_cfg
        config.doxtr_globals = globals_cfg

    # Never dark-invert Saffron logo variants or food photography
    excl = list(getattr(config, "doxtr_image_exclude_patterns", None) or [])
    for pat in ("saffron_logo_*.png", "*_dark.png"):
        if pat not in excl:
            excl.append(pat)
    config.doxtr_image_exclude_patterns = excl

    # Native standalone .jsonld recipe source parsing & backwards compatibility
    native_jsonld = bool(getattr(config, "doxtr_theme_saffron_native_jsonld", True))
    if not native_jsonld:
        reg = getattr(app, "registry", None)
        reg_suffix = getattr(reg, "source_suffix", None) if reg is not None else None
        if isinstance(reg_suffix, dict):
            reg_suffix.pop(".jsonld", None)
        src_suffix = getattr(config, "source_suffix", None)
        if isinstance(src_suffix, dict) and ".jsonld" in src_suffix:
            config.source_suffix = {k: v for k, v in src_suffix.items() if k != ".jsonld"}
        elif isinstance(src_suffix, (list, tuple, set)) and ".jsonld" in src_suffix:
            config.source_suffix = [s for s in src_suffix if s != ".jsonld"]
    else:
        srcdir_raw = getattr(app, "srcdir", None)
        if srcdir_raw:
            exclude_patterns = list(getattr(config, "exclude_patterns", None) or [])
            wrapped = find_rst_referenced_jsonld(
                Path(str(srcdir_raw)),
                existing_excludes=exclude_patterns,
            )
            changed = False
            for rel_path in wrapped:
                if rel_path not in exclude_patterns:
                    exclude_patterns.append(rel_path)
                    changed = True
            if changed:
                config.exclude_patterns = exclude_patterns


def _copy_saffron_logos_to_outdir(app: Any) -> None:
    builder = getattr(app, "builder", None)
    if builder is None:
        return
    fmt = str(getattr(builder, "format", "") or "").lower()
    name = str(getattr(builder, "name", "") or "").lower()
    if fmt != "html" and not name.startswith("epub"):
        return
    if not bool(getattr(app.config, "doxtr_theme_saffron_show_logo", True)):
        return
    outdir = getattr(app, "outdir", None)
    if not outdir:
        return
    static_dir = Path(str(outdir)) / "_static"
    static_dir.mkdir(parents=True, exist_ok=True)
    for fname in ("saffron_logo_light.png", "saffron_logo_dark.png"):
        src = ASSETS_DIR / fname
        if src.is_file():
            dst = static_dir / fname
            if not dst.is_file():
                shutil.copy2(src, dst)


def _on_builder_inited_copy_logos(app: Any) -> None:
    _copy_saffron_logos_to_outdir(app)


def _on_build_finished_copy_logos(app: Any, exception: Exception | None) -> None:
    if exception is not None:
        return
    _copy_saffron_logos_to_outdir(app)


def setup(app: Any) -> dict[str, Any]:
    """Sphinx extension entry point orchestrating Saffron across all output formats."""
    register_brand_theme(SAFFRON_THEME_SPEC)

    add_config_value_if_missing(app, "doxtr_theme_saffron_unit_system", "original", "env")
    add_config_value_if_missing(app, "doxtr_theme_saffron_decimal_separator", "auto", "env")
    add_config_value_if_missing(app, "doxtr_theme_saffron_smart_units", True, "env")
    add_config_value_if_missing(app, "doxtr_theme_saffron_jsonld", True, "env")
    add_config_value_if_missing(app, "doxtr_theme_saffron_default_format", "auto", "env")
    add_config_value_if_missing(app, "doxtr_theme_saffron_schema_url", SCHEMA_ORG_RECIPE_URL, "env")
    add_config_value_if_missing(app, "doxtr_theme_saffron_export_jsonld", True, "env")
    add_config_value_if_missing(app, "doxtr_theme_saffron_nutrition_mode", "auto", "env")
    add_config_value_if_missing(app, "doxtr_theme_saffron_nutrition_db", "", "env")
    add_config_value_if_missing(app, "doxtr_theme_saffron_pantry", "", "env")
    add_config_value_if_missing(app, "doxtr_theme_saffron_nutrition_fields", list(DEFAULT_NUTRITION_FIELDS), "env")
    add_config_value_if_missing(app, "doxtr_theme_saffron_nutrition_warn_unmatched", True, "env")
    add_config_value_if_missing(app, "doxtr_theme_saffron_show_logo", True, "env")
    add_config_value_if_missing(app, "doxtr_theme_saffron_cookbook_meta", {}, "env")
    add_config_value_if_missing(app, "doxtr_theme_saffron_native_jsonld", True, "env")
    add_config_value_if_missing(app, "doxtr_theme_saffron_contribute_url", "", "html")
    add_config_value_if_missing(app, "doxtr_theme_saffron_contribute_branch", "main", "html")
    add_config_value_if_missing(app, "doxtr_theme_saffron_contribute_dir", "source", "html")
    add_config_value_if_missing(app, "doxtr_theme_saffron_public_base_url", "", "env")
    add_config_value_if_missing(app, "doxtr_theme_saffron_export_catalog_api", False, "env")
    add_config_value_if_missing(app, "doxtr_theme_saffron_kitchen_connect", False, "html")
    add_config_value_if_missing(app, "doxtr_theme_saffron_translations_dir", "locales", "env")
    add_config_value_if_missing(app, "doxtr_theme_saffron_languages", [], "env")
    add_config_value_if_missing(app, "doxtr_theme_saffron_language_url_pattern", "../{lang}/{pagename}.html", "html")
    add_config_value_if_missing(app, "doxtr_theme_saffron_downloads_enabled", False, "html")
    add_config_value_if_missing(app, "doxtr_theme_saffron_downloads_manifest", "_static/doxtr-downloads-manifest.js", "html")
    add_config_value_if_missing(app, "doxtr_theme_saffron_part_bg_enabled", True, "env")
    add_config_value_if_missing(app, "doxtr_theme_saffron_part_bg_light", "", "env")
    add_config_value_if_missing(app, "doxtr_theme_saffron_part_bg_dark", "", "env")
    add_config_value_if_missing(app, "doxtr_theme_saffron_part_bg_map", {}, "env")
    add_config_value_if_missing(app, "doxtr_theme_saffron_hero_darken", 0.55, "env")
    add_config_value_if_missing(app, "doxtr_theme_saffron_cover_bg_enabled", True, "env")
    add_config_value_if_missing(app, "doxtr_theme_saffron_cover_bg_light", "", "env")
    add_config_value_if_missing(app, "doxtr_theme_saffron_cover_bg_dark", "", "env")

    app.add_source_suffix(".jsonld", "saffron-recipe")
    app.add_source_parser(JsonLdRecipeParser)

    register_saffron_directives(app)
    app.connect("config-inited", _on_config_inited_saffron, priority=150)
    app.connect("builder-inited", _on_builder_inited_copy_logos, priority=550)
    app.connect("build-finished", _on_build_finished_copy_logos, priority=450)

    resolved = setup_brand_theme(app, "saffron")
    return {
        "version": __version__,
        "parallel_read_safe": True,
        "parallel_write_safe": True,
        "resolved_layouts": resolved,
    }


__all__ = [
    "__version__",
    "PACKAGE_DIR",
    "ASSETS_DIR",
    "FONTS_DIR",
    "SAFFRON_LIGHT_PALETTE",
    "SAFFRON_DARK_PALETTE",
    "SAFFRON_FONTS",
    "SAFFRON_BRANDING",
    "SAFFRON_HTML_OPTIONS",
    "SAFFRON_EPUB_OPTIONS",
    "SAFFRON_PDF_DEFAULTS",
    "SAFFRON_SWIFT_OPTIONS",
    "SAFFRON_AI_GUIDANCE",
    "SAFFRON_THEME_SPEC",
    "SCHEMA_ORG_RECIPE_URL",
    "apply_auto_categories",
    "detect_recipe_format",
    "infer_recipe_categories",
    "load_schema_recipe",
    "schema_to_saffron_model",
    "saffron_to_schema_jsonld",
    "serialize_schema_rdf",
    "DEFAULT_NUTRITION_BASIS",
    "DEFAULT_NUTRITION_FIELDS",
    "NUTRITION_PRESETS",
    "NUTRITION_PRESET_KEYS",
    "NUTRITION_SORT_MODES",
    "NutritionLookupEngine",
    "active_macro_for_state",
    "compute_nutrition_metrics",
    "compute_recipe_nutrition_from_ingredients",
    "load_bundled_ingredients",
    "matches_nutrition_filters",
    "nutrition_sort_key",
    "collect_all_recipes",
    "JsonLdRecipeParser",
    "find_rst_referenced_jsonld",
    "fork_recipe",
    "import_recipe",
    "setup",
]
