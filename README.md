# doxtr-theme-saffron

Editorial culinary & recipe brand theme for [Doxtr](https://github.com/doxtr) across HTML5, LuaLaTeX PDF, EPUB3, Confluence, Hugo, and plain text.

## Highlights

- **Warm food-magazine palette** (Light parchment & terracotta / Dark cast-iron espresso & saffron coral), WCAG AA verified (`>= 4.5:1`) across `page`, `surface`, and `surface_alt`.
- **Bundled static OFL typography**: Crimson Text (display/headings), Lato (body/UI), and IBM Plex Mono (timings, temperatures, tabular quantities).
- **Structured recipe directives & inline roles**:
  - `.. recipe::`, `.. ingredients::`, `.. steps::`, `.. equipment::`, `.. nutrition::`, `.. recipe-note::`, `.. recipe-index::`
  - `:qty:` (live-recalculating inline quantity) and `:timer:` (interactive kitchen timer pill in HTML)
- **Universal quantity parser** (`doxtr_theme_saffron.quantities`): supports European comma decimals (`1,5 kg`), dot decimals (`1.5 kg`), fractions (`1/2`, `1 1/2`, `¾`), ranges (`2–3`), attached units (`500g`, `1,5kg`), qualitative items (`to taste`), and metric ↔ imperial conversions.
- **Specialized multi-format renderers** for HTML5 (with `schema.org/Recipe` JSON-LD), EPUB3 (zero-JS, valid XML), LuaLaTeX PDF (cookbook cards & print macros), Confluence, Hugo/AsciiDoc/Docx, and plain text/man/texinfo.

## Quick Start

```python
extensions = ["doxtr_theme_saffron"]
doxtr_theme_saffron_unit_system = "original"       # "original" | "metric" | "us"
doxtr_theme_saffron_decimal_separator = "auto"     # "auto" | "." | ","
doxtr_theme_saffron_smart_units = True
doxtr_theme_saffron_jsonld = True
doxtr_theme_saffron_show_logo = True
```

## License

MIT — see [LICENSE](LICENSE).
