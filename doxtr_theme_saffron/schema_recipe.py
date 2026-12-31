"""Canonical ``https://schema.org/Recipe`` data backend for Doxtr Saffron.

Supports parsing and converting across every schema.org Recipe serialization:
- JSON-LD (``.jsonld``, ``.json``, ``@graph``, or HTML ``<script type="application/ld+json">``)
- Microdata (``itemscope`` / ``itemtype="https://schema.org/Recipe"`` / ``itemprop``)
- RDFa (``vocab="https://schema.org/"`` / ``typeof="Recipe"`` / ``property``)
- W3C RDF via ``rdflib`` (Turtle, RDF/XML, N-Triples, N3, TriG, N-Quads)
- Without markup (plain HTML headings/lists or structured plain text)

Zero Sphinx dependencies so standalone scripts and tests can import this directly.
"""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup, Tag
from rdflib import BNode, Graph, Literal, Namespace, URIRef
from rdflib.collection import Collection
from rdflib.namespace import RDF

from .quantities import (
    format_human_duration,
    format_iso_duration,
    parse_duration_minutes,
    parse_ingredients_lines,
    parse_servings,
    parse_temperature,
    parse_weight_grams,
)

SCHEMA_ORG_RECIPE_URL = "https://schema.org/Recipe"
SCHEMA_CONTEXT = "https://schema.org"
_SCHEMA_HTTPS_NS = Namespace("https://schema.org/")
_SCHEMA_HTTP_NS = Namespace("http://schema.org/")

DIET_URI_TO_LABEL: dict[str, str] = {
    "VeganDiet": "vegan",
    "VegetarianDiet": "vegetarian",
    "GlutenFreeDiet": "gluten-free",
    "LowLactoseDiet": "dairy-free",
    "DiabeticDiet": "diabetic",
    "HalalDiet": "halal",
    "HinduDiet": "hindu",
    "KosherDiet": "kosher",
    "LowCalorieDiet": "low-calorie",
    "LowFatDiet": "low-fat",
    "LowSaltDiet": "low-salt",
}

DIET_LABEL_TO_URI: dict[str, str] = {
    "vegan": "https://schema.org/VeganDiet",
    "vegetarian": "https://schema.org/VegetarianDiet",
    "gluten-free": "https://schema.org/GlutenFreeDiet",
    "gluten free": "https://schema.org/GlutenFreeDiet",
    "glutenfree": "https://schema.org/GlutenFreeDiet",
    "dairy-free": "https://schema.org/LowLactoseDiet",
    "dairy free": "https://schema.org/LowLactoseDiet",
    "lactose-free": "https://schema.org/LowLactoseDiet",
    "low-lactose": "https://schema.org/LowLactoseDiet",
    "diabetic": "https://schema.org/DiabeticDiet",
    "halal": "https://schema.org/HalalDiet",
    "hindu": "https://schema.org/HinduDiet",
    "kosher": "https://schema.org/KosherDiet",
    "low-calorie": "https://schema.org/LowCalorieDiet",
    "low-fat": "https://schema.org/LowFatDiet",
    "low-salt": "https://schema.org/LowSaltDiet",
    "low-sodium": "https://schema.org/LowSaltDiet",
}

NUTRITION_SCHEMA_TO_LABEL: dict[str, str] = {
    "calories": "Calories",
    "proteinContent": "Protein",
    "carbohydrateContent": "Carbs",
    "fatContent": "Fat",
    "saturatedFatContent": "Saturated Fat",
    "unsaturatedFatContent": "Unsaturated Fat",
    "transFatContent": "Trans Fat",
    "fiberContent": "Fiber",
    "sugarContent": "Sugar",
    "sodiumContent": "Sodium",
    "cholesterolContent": "Cholesterol",
}

NUTRITION_LABEL_TO_SCHEMA: dict[str, str] = {
    "calories": "calories",
    "calorie": "calories",
    "energy": "calories",
    "kcal": "calories",
    "protein": "proteinContent",
    "proteins": "proteinContent",
    "carbs": "carbohydrateContent",
    "carb": "carbohydrateContent",
    "carbohydrates": "carbohydrateContent",
    "carbohydrate": "carbohydrateContent",
    "fat": "fatContent",
    "total fat": "fatContent",
    "saturated fat": "saturatedFatContent",
    "unsaturated fat": "unsaturatedFatContent",
    "trans fat": "transFatContent",
    "fiber": "fiberContent",
    "fibre": "fiberContent",
    "dietary fiber": "fiberContent",
    "sugar": "sugarContent",
    "sugars": "sugarContent",
    "sodium": "sodiumContent",
    "cholesterol": "cholesterolContent",
}

_FORMAT_ALIASES: dict[str, str] = {
    "auto": "auto",
    "json-ld": "json-ld",
    "jsonld": "json-ld",
    "json": "json-ld",
    "microdata": "microdata",
    "rdfa": "rdfa",
    "turtle": "turtle",
    "ttl": "turtle",
    "rdfxml": "rdfxml",
    "rdf+xml": "rdfxml",
    "rdf-xml": "rdfxml",
    "xml": "rdfxml",
    "nt": "nt",
    "ntriples": "nt",
    "n-triples": "nt",
    "n3": "n3",
    "trig": "trig",
    "nquads": "nquads",
    "n-quads": "nquads",
    "nq": "nquads",
    "rdf": "rdf",
    "none": "none",
    "without-markup": "none",
    "without_markup": "none",
    "plain": "none",
    "text": "none",
    "html": "none",
    "rst": "rst",
}

_EXT_TO_FORMAT: dict[str, str] = {
    ".jsonld": "json-ld",
    ".json": "json-ld",
    ".ttl": "turtle",
    ".turtle": "turtle",
    ".rdf": "rdfxml",
    ".xml": "rdfxml",
    ".nt": "nt",
    ".n3": "n3",
    ".trig": "trig",
    ".nq": "nquads",
}

_RDF_FORMAT_MAP: dict[str, str] = {
    "turtle": "turtle",
    "rdfxml": "xml",
    "nt": "nt",
    "n3": "n3",
    "trig": "trig",
    "nquads": "nquads",
    "rdf": "turtle",
}

_DEFAULT_NOTE_TITLES: dict[str, str] = {
    "tip": "Chef's Tip",
    "pairing": "Serving & Pairing",
    "storage": "Storage",
    "swap": "Ingredient Swap",
    "make-ahead": "Make Ahead",
    "note": "Baker's Note",
}


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")
    return slug or "recipe"


def _strip_schema_prefix(term: str) -> str:
    s = str(term or "").strip()
    for prefix in ("https://schema.org/", "http://schema.org/", "schema:", "sdo:"):
        if s.startswith(prefix):
            return s[len(prefix) :]
    return s


def _as_list(val: Any) -> list[Any]:
    if val is None:
        return []
    if isinstance(val, list):
        return val
    return [val]


CANONICAL_CATEGORY_TREE: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "bread-baking",
        "Bread & Baking",
        (
            "Sourdough & Hearth Breads",
            "Regional & Traditional Breads",
            "Rolls & Flatbreads",
            "Sweet & Enriched Bakes",
            "Cookies & Biscuits",
            "Savory Bakes & Quiches",
        ),
    ),
    (
        "breakfast",
        "Breakfast & Brunch",
        (
            "Eggs & Savory Skillets",
            "Pancakes & Sweet Skillets",
            "Porridges & Granola",
            "Brunch Pastries & Toasts",
        ),
    ),
    (
        "mains",
        "Mains",
        (
            "Pasta & Noodles",
            "Rice & Grains",
            "Pizza & Flammkuchen",
            "Raclette & Table Sharing",
            "Meat & Poultry",
            "Fish & Seafood",
            "Plant-Based & Bowls",
            "Sweet Mains",
        ),
    ),
    (
        "soups-salads",
        "Soups & Salads",
        (
            "Creamy & Blended Soups",
            "Broths & Stews",
            "Warm & Roasted Salads",
            "Fresh & Leafy Salads",
            "Grain & Legume Salads",
        ),
    ),
    (
        "sides-starters",
        "Sides & Starters",
        (
            "Appetizers & Small Plates",
            "Vegetable Sides",
            "Potatoes & Dumplings",
            "Dips & Spreads",
        ),
    ),
    (
        "desserts",
        "Desserts",
        (
            "Cakes & Tortes",
            "Cookies & Biscuits",
            "Puddings & Sweet Porridges",
            "Pies & Tarts",
            "Frozen & Fruit Desserts",
        ),
    ),
    (
        "drinks",
        "Drinks",
        (
            "Coffee & Tea",
            "Smoothies & Lemonades",
            "Cocktails & Mocktails",
            "Fermented & Infused Drinks",
        ),
    ),
    (
        "pantry-sauces",
        "Pantry & Sauces",
        (
            "Sauces & Dressings",
            "Preserves & Ferments",
            "Stocks & Broths",
            "Spices & Infused Oils",
        ),
    ),
)

_TOP_LEVEL_CANONICAL: dict[str, str] = {
    **{label.lower(): label for _slug, label, _subs in CANONICAL_CATEGORY_TREE},
    "breakfast": "Breakfast & Brunch",
    "pantry": "Pantry & Sauces",
}
_SUBCAT_CANONICAL: dict[str, str] = {
    **{
        sub.lower(): sub
        for _slug, _label, subs in CANONICAL_CATEGORY_TREE
        for sub in subs
    },
    "pizza, flammkuchen & flatbreads": "Pizza & Flammkuchen",
    "raclette, fondue & table sharing": "Raclette & Table Sharing",
    "raclette & fondue": "Raclette & Table Sharing",
}
_VALID_PARENT_SUBS: dict[str, set[str]] = {
    label.lower(): {sub.lower() for sub in subs}
    for _slug, label, subs in CANONICAL_CATEGORY_TREE
}


def split_category_path(raw: str) -> tuple[str, str]:
    """Split ``'Category / Subcategory'`` (or ``'›'``) into canonical ``(parent, subcategory)``."""
    text = str(raw or "").strip()
    if not text:
        return "", ""
    parent_raw = text
    sub_raw = ""
    for sep in ("/", "›"):
        if sep in text:
            parent_raw, sub_raw = text.split(sep, 1)
            break
    parent_clean = parent_raw.strip()
    sub_clean = sub_raw.strip()
    parent = _TOP_LEVEL_CANONICAL.get(parent_clean.lower(), parent_clean)
    sub = _SUBCAT_CANONICAL.get(sub_clean.lower(), sub_clean) if sub_clean else ""
    return parent, sub


def format_category_path(parent: str, sub: str = "", *, sep: str = " / ") -> str:
    p = str(parent or "").strip()
    s = str(sub or "").strip()
    if p and s:
        return f"{p}{sep}{s}"
    return p or s


def category_match_keys(courses: list[str] | tuple[str, ...]) -> list[str]:
    """Return deduplicated lowercase match keys including both parent and full paths."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in courses or ():
        parent, sub = split_category_path(str(raw or ""))
        if parent:
            pk = parent.lower()
            if pk not in seen:
                seen.add(pk)
                out.append(pk)
        if parent and sub:
            fk = format_category_path(parent, sub, sep=" / ").lower()
            if fk not in seen:
                seen.add(fk)
                out.append(fk)
    return out


def normalize_recipe_categories(raw: Any) -> list[str]:
    """Normalize a single or multi-value ``recipeCategory`` into canonical ordered paths.

    Lists/tuples preserve commas inside individual elements; a plain string is
    split on commas. Top-level aliases (e.g. ``Breakfast`` -> ``Breakfast & Brunch``)
    and ``/`` or ``›`` separators are normalized to ``Category / Subcategory``.
    """
    if raw is None:
        return []
    is_seq = isinstance(raw, (list, tuple))
    items = list(raw) if is_seq else [raw]
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        if item is None:
            continue
        if isinstance(item, dict):
            s = str(item.get("@value") or item.get("name") or "").strip()
        else:
            s = str(item).strip()
        if not s:
            continue
        parts = [s] if is_seq else s.split(",")
        for part in parts:
            clean = part.strip()
            if not clean:
                continue
            parent, sub = split_category_path(clean)
            norm = format_category_path(parent, sub, sep=" / ")
            low = norm.lower()
            if norm and low not in seen:
                seen.add(low)
                out.append(norm)
    return out


def _ascii_fold_cat(text: str) -> str:
    """Fold Unicode diacritics and special Latin ligatures for category matching."""
    s = str(text or "")
    for src, dst in (
        ("ß", "ss"),
        ("ẞ", "ss"),
        ("œ", "oe"),
        ("Œ", "oe"),
        ("æ", "ae"),
        ("Æ", "ae"),
        ("ħ", "h"),
        ("Ħ", "h"),
        ("ø", "o"),
        ("Ø", "o"),
    ):
        s = s.replace(src, dst)
    decomposed = unicodedata.normalize("NFKD", s)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()
    return re.sub(r"\s+", " ", stripped).strip()


_EXTERNAL_TOP_LEVEL_HINTS: dict[str, str] = {
    # Bread & Baking
    "bread & baking": "Bread & Baking",
    "bread": "Bread & Baking",
    "breads": "Bread & Baking",
    "baking": "Bread & Baking",
    "bake": "Bread & Baking",
    "baked goods": "Bread & Baking",
    "brot & backen": "Bread & Baking",
    "brot": "Bread & Baking",
    "backen": "Bread & Baking",
    "backerei": "Bread & Baking",
    "geback": "Bread & Baking",
    "kleingeback": "Bread & Baking",
    "pain & boulangerie": "Bread & Baking",
    "pain": "Bread & Baking",
    "boulangerie": "Bread & Baking",
    "pane & prodotti da forno": "Bread & Baking",
    "pane": "Bread & Baking",
    "panificazione": "Bread & Baking",
    "pan y horneado": "Bread & Baking",
    "pan": "Bread & Baking",
    "panaderia": "Bread & Baking",
    "hornear": "Bread & Baking",
    "hobz u hami": "Bread & Baking",
    "hobz": "Bread & Baking",
    "hami": "Bread & Baking",
    # Breakfast & Brunch
    "breakfast & brunch": "Breakfast & Brunch",
    "breakfast": "Breakfast & Brunch",
    "brunch": "Breakfast & Brunch",
    "fruhstuck & brunch": "Breakfast & Brunch",
    "fruhstuck": "Breakfast & Brunch",
    "fruehstueck": "Breakfast & Brunch",
    "petit-dejeuner & brunch": "Breakfast & Brunch",
    "petit-dejeuner": "Breakfast & Brunch",
    "petit dejeuner": "Breakfast & Brunch",
    "colazione & brunch": "Breakfast & Brunch",
    "colazione": "Breakfast & Brunch",
    "desayuno & brunch": "Breakfast & Brunch",
    "desayuno": "Breakfast & Brunch",
    "kolazzjon u brunch": "Breakfast & Brunch",
    "kolazzjon": "Breakfast & Brunch",
    # Mains
    "mains": "Mains",
    "main": "Mains",
    "main course": "Mains",
    "main courses": "Mains",
    "main dish": "Mains",
    "main dishes": "Mains",
    "dinner": "Mains",
    "lunch": "Mains",
    "entree": "Mains",
    "entrees": "Mains",
    "supper": "Mains",
    "hauptgerichte": "Mains",
    "hauptgericht": "Mains",
    "hauptspeise": "Mains",
    "hauptspeisen": "Mains",
    "abendessen": "Mains",
    "mittagessen": "Mains",
    "plats principaux": "Mains",
    "plat principal": "Mains",
    "diner": "Mains",
    "dejeuner": "Mains",
    "piatti principali": "Mains",
    "piatto principale": "Mains",
    "primi piatti": "Mains",
    "secondi piatti": "Mains",
    "cena": "Mains",
    "pranzo": "Mains",
    "platos principales": "Mains",
    "plato principal": "Mains",
    "almuerzo": "Mains",
    "ikliet ewlenin": "Mains",
    "ikla ewlenija": "Mains",
    "pranzu": "Mains",
    # Soups & Salads
    "soups & salads": "Soups & Salads",
    "soup": "Soups & Salads",
    "soups": "Soups & Salads",
    "salad": "Soups & Salads",
    "salads": "Soups & Salads",
    "stew": "Soups & Salads",
    "stews": "Soups & Salads",
    "suppen & salate": "Soups & Salads",
    "suppe": "Soups & Salads",
    "suppen": "Soups & Salads",
    "eintopf": "Soups & Salads",
    "eintopfe": "Soups & Salads",
    "salat": "Soups & Salads",
    "salate": "Soups & Salads",
    "soupes & salades": "Soups & Salads",
    "soupe": "Soups & Salads",
    "soupes": "Soups & Salads",
    "potage": "Soups & Salads",
    "salade": "Soups & Salads",
    "salades": "Soups & Salads",
    "zuppe & insalate": "Soups & Salads",
    "zuppa": "Soups & Salads",
    "zuppe": "Soups & Salads",
    "minestra": "Soups & Salads",
    "insalata": "Soups & Salads",
    "insalate": "Soups & Salads",
    "sopas & ensaladas": "Soups & Salads",
    "sopa": "Soups & Salads",
    "sopas": "Soups & Salads",
    "ensalada": "Soups & Salads",
    "ensaladas": "Soups & Salads",
    "sopop u insalati": "Soups & Salads",
    "soppa": "Soups & Salads",
    "sopop": "Soups & Salads",
    # Sides & Starters
    "sides & starters": "Sides & Starters",
    "side": "Sides & Starters",
    "sides": "Sides & Starters",
    "side dish": "Sides & Starters",
    "side dishes": "Sides & Starters",
    "starter": "Sides & Starters",
    "starters": "Sides & Starters",
    "appetizer": "Sides & Starters",
    "appetizers": "Sides & Starters",
    "snack": "Sides & Starters",
    "snacks": "Sides & Starters",
    "beilagen & vorspeisen": "Sides & Starters",
    "beilage": "Sides & Starters",
    "beilagen": "Sides & Starters",
    "vorspeise": "Sides & Starters",
    "vorspeisen": "Sides & Starters",
    "accompagnements & entrees": "Sides & Starters",
    "accompagnement": "Sides & Starters",
    "hors-d'oeuvre": "Sides & Starters",
    "contorni & antipasti": "Sides & Starters",
    "antipasto": "Sides & Starters",
    "antipasti": "Sides & Starters",
    "contorno": "Sides & Starters",
    "contorni": "Sides & Starters",
    "guarniciones & entrantes": "Sides & Starters",
    "entrante": "Sides & Starters",
    "entrantes": "Sides & Starters",
    "guarnicion": "Sides & Starters",
    "tapas": "Sides & Starters",
    "aperitivo": "Sides & Starters",
    "aperitivos": "Sides & Starters",
    "antipast": "Sides & Starters",
    "kontorn": "Sides & Starters",
    # Desserts
    "desserts": "Desserts",
    "dessert": "Desserts",
    "sweets": "Desserts",
    "sweet": "Desserts",
    "nachtisch": "Desserts",
    "nachspeise": "Desserts",
    "nachspeisen": "Desserts",
    "sussspeise": "Desserts",
    "sussspeisen": "Desserts",
    "patisserie": "Desserts",
    "dolci": "Desserts",
    "dolce": "Desserts",
    "postres": "Desserts",
    "postre": "Desserts",
    "reposteria": "Desserts",
    "helu": "Desserts",
    # Drinks
    "drinks": "Drinks",
    "drink": "Drinks",
    "beverage": "Drinks",
    "beverages": "Drinks",
    "cocktail": "Drinks",
    "cocktails": "Drinks",
    "getranke": "Drinks",
    "getrank": "Drinks",
    "boissons": "Drinks",
    "boisson": "Drinks",
    "bevande": "Drinks",
    "bevanda": "Drinks",
    "bebidas": "Drinks",
    "bebida": "Drinks",
    "xorb": "Drinks",
    "xarba": "Drinks",
    # Pantry & Sauces
    "pantry & sauces": "Pantry & Sauces",
    "pantry": "Pantry & Sauces",
    "sauce": "Pantry & Sauces",
    "sauces": "Pantry & Sauces",
    "condiment": "Pantry & Sauces",
    "condiments": "Pantry & Sauces",
    "preserve": "Pantry & Sauces",
    "preserves": "Pantry & Sauces",
    "vorrat & saucen": "Pantry & Sauces",
    "vorrat": "Pantry & Sauces",
    "sosse": "Pantry & Sauces",
    "eingemachtes": "Pantry & Sauces",
    "placard & sauces": "Pantry & Sauces",
    "dispensa e salse": "Pantry & Sauces",
    "dispensa": "Pantry & Sauces",
    "salse": "Pantry & Sauces",
    "salsa": "Pantry & Sauces",
    "despensa y salsas": "Pantry & Sauces",
    "despensa": "Pantry & Sauces",
    "salsas": "Pantry & Sauces",
    "dispensa u zlazi": "Pantry & Sauces",
    "zlazi": "Pantry & Sauces",
}

_DIRECT_CATEGORY_HINTS: dict[str, str] = {
    "raclette": "Mains / Raclette & Table Sharing",
    "fondue": "Mains / Raclette & Table Sharing",
    "kasefondue": "Mains / Raclette & Table Sharing",
    "kaesefondue": "Mains / Raclette & Table Sharing",
    "fonduta": "Mains / Raclette & Table Sharing",
    "party": "Mains / Raclette & Table Sharing",
    "partyrezepte": "Mains / Raclette & Table Sharing",
    "partyrezept": "Mains / Raclette & Table Sharing",
    "partyfood": "Mains / Raclette & Table Sharing",
    "party food": "Mains / Raclette & Table Sharing",
    "tischgrill": "Mains / Raclette & Table Sharing",
    "table sharing": "Mains / Raclette & Table Sharing",
    "gesellschaftsessen": "Mains / Raclette & Table Sharing",
    "pizza": "Mains / Pizza & Flammkuchen",
    "pizzas": "Mains / Pizza & Flammkuchen",
    "pizzen": "Mains / Pizza & Flammkuchen",
    "flammkuchen": "Mains / Pizza & Flammkuchen",
    "tarte flambee": "Mains / Pizza & Flammkuchen",
    "tartes flambees": "Mains / Pizza & Flammkuchen",
    "flammekueche": "Mains / Pizza & Flammkuchen",
    "pasta": "Mains / Pasta & Noodles",
    "noodles": "Mains / Pasta & Noodles",
    "nudeln": "Mains / Pasta & Noodles",
    "pates": "Mains / Pasta & Noodles",
    "spaghetti": "Mains / Pasta & Noodles",
    "risotto": "Mains / Rice & Grains",
    "kuchen": "Desserts / Cakes & Tortes",
    "torte": "Desserts / Cakes & Tortes",
    "cake": "Desserts / Cakes & Tortes",
    "cakes": "Desserts / Cakes & Tortes",
    "cookie": "Bread & Baking / Cookies & Biscuits",
    "cookies": "Bread & Baking / Cookies & Biscuits",
    "biscuit": "Bread & Baking / Cookies & Biscuits",
    "biscuits": "Bread & Baking / Cookies & Biscuits",
    "keks": "Bread & Baking / Cookies & Biscuits",
    "kekse": "Bread & Baking / Cookies & Biscuits",
    "platzchen": "Bread & Baking / Cookies & Biscuits",
    "plaetzchen": "Bread & Baking / Cookies & Biscuits",
    "weihnachtsplatzchen": "Bread & Baking / Cookies & Biscuits",
    "guetzli": "Bread & Baking / Cookies & Biscuits",
}

# Weighted keyword table for all 40 canonical (Parent / Subcategory) paths.
# Each entry maps a canonical path to tuple of (folded_phrase, weight_multiplier).
_SUBCAT_KEYWORD_RULES: dict[str, tuple[tuple[str, float], ...]] = {
    "Bread & Baking / Sourdough & Hearth Breads": (
        ("sourdough", 1.0), ("sauerteig", 1.0), ("sauerteigbrot", 1.1), ("levain", 1.0),
        ("lievito madre", 1.0), ("pasta madre", 1.0), ("masa madre", 1.0),
        ("hmira naturali", 1.0), ("hearth bread", 1.0), ("bauernbrot", 1.0),
        ("boule", 0.9), ("batard", 0.9), ("pain de campagne", 1.0), ("country loaf", 1.0),
        ("starter", 0.5), ("anstellgut", 0.9), ("banneton", 0.8),
    ),
    "Bread & Baking / Regional & Traditional Breads": (
        ("baslerbrot", 1.2), ("schaffhauserbrot", 1.2), ("neuenburgerbrot", 1.2),
        ("urnerbrot", 1.2), ("solothurnerbrot", 1.2), ("hobz tal-malti", 1.2),
        ("hobz tal malti", 1.2), ("maltese bread", 1.1), ("kantonsbrot", 1.1),
        ("ruchbrot", 1.0), ("roggenbrot", 1.0), ("dinkelbrot", 1.0), ("mischbrot", 1.0),
        ("vollkornbrot", 1.0), ("weissbrot", 1.0), ("hefebrot", 1.0), ("baguette", 1.0),
        ("ciabatta", 1.0), ("rye bread", 1.0), ("pumpernickel", 1.0), ("challah", 1.0),
        ("soda bread", 1.0), ("bread", 0.7), ("brot", 0.7), ("pain", 0.7), ("pane", 0.7),
        ("hobz", 0.8), ("loaf", 0.7), ("laib", 0.8),
    ),
    "Bread & Baking / Rolls & Flatbreads": (
        ("bread roll", 1.0), ("bread rolls", 1.0), ("dinner roll", 1.0), ("rolls", 0.8),
        ("brotchen", 0.9), ("broetchen", 0.9), ("semmel", 1.0), ("semmeln", 1.0),
        ("laugenbrotchen", 1.0), ("brezel", 1.0), ("pretzel", 1.0), ("bagel", 1.0),
        ("flatbread", 1.0), ("fladenbrot", 1.0), ("focaccia", 1.0), ("naan", 1.0),
        ("pita", 1.0), ("tortilla", 0.9), ("chapati", 1.0), ("roti", 1.0),
        ("lavash", 1.0), ("fougasse", 1.0), ("bun", 0.8), ("buns", 0.8),
    ),
    "Bread & Baking / Sweet & Enriched Bakes": (
        ("brioche", 1.0), ("babka", 1.0), ("stollen", 1.0), ("zopf", 1.0),
        ("butterzopf", 1.0), ("hefezopf", 1.0), ("hefegeback", 1.0), ("cinnamon roll", 1.0),
        ("zimtschnecke", 1.0), ("zimtschnecken", 1.0), ("cardamom bun", 1.0),
        ("cardamom buns", 1.0), ("croissant", 1.0), ("pain au chocolat", 1.0),
        ("panettone", 1.0), ("kugelhopf", 1.0), ("gugelhupf", 1.0), ("scone", 1.0),
        ("scones", 1.0), ("sweet roll", 1.0), ("milchbrot", 1.0),
    ),
    "Bread & Baking / Cookies & Biscuits": (
        ("cookie", 1.0), ("cookies", 1.0), ("biscuit", 1.0), ("biscuits", 1.0),
        ("keks", 1.0), ("kekse", 1.0), ("keksdose", 0.9), ("platzchen", 1.0),
        ("plaetzchen", 1.0), ("weihnachtsplatzchen", 1.1), ("butterplatzchen", 1.1),
        ("hildabrotchen", 1.2), ("spitzbuben", 1.1), ("linzer", 0.9), ("guetzli", 1.1),
        ("sable", 1.0), ("sables", 1.0), ("biscotto", 1.0), ("biscotti", 1.0),
        ("galleta", 1.0), ("galletas", 1.0), ("biskuttini", 1.0), ("shortbread", 1.0),
        ("macaron", 1.0), ("lebkuchen", 1.0), ("ausstechen", 0.8),
    ),
    "Bread & Baking / Savory Bakes & Quiches": (
        ("quiche", 1.0), ("zwiebelkuchen", 1.0), ("laugengeback", 1.0), ("savory tart", 1.0),
        ("tarte salee", 1.0), ("torta salata", 1.0), ("empanada", 1.0), ("empanadas", 1.0),
        ("galette", 0.9), ("pastizzi", 1.0), ("sausage roll", 1.0), ("pot pie", 0.9),
        ("strudel", 0.8), ("spanakopita", 1.0), ("borek", 1.0),
    ),
    "Breakfast & Brunch / Eggs & Savory Skillets": (
        ("omelette", 1.0), ("omelet", 1.0), ("frittata", 1.0), ("shakshuka", 1.0),
        ("scrambled eggs", 1.0), ("ruhrei", 1.0), ("ruehrei", 1.0), ("poached egg", 1.0),
        ("eggs benedict", 1.0), ("spiegelei", 1.0), ("bauernfruhstuck", 1.0),
        ("breakfast skillet", 1.0), ("huevos rancheros", 1.0), ("menemen", 1.0),
    ),
    "Breakfast & Brunch / Pancakes & Sweet Skillets": (
        ("pancake", 1.0), ("pancakes", 1.0), ("pfannkuchen", 1.0), ("waffle", 1.0),
        ("waffles", 1.0), ("waffel", 1.0), ("waffeln", 1.0), ("crepe", 1.0),
        ("crepes", 1.0), ("french toast", 1.0), ("arme ritter", 1.0),
        ("dutch baby", 1.0), ("kaiserschmarrn", 0.9), ("blini", 0.9), ("tortitas", 1.0),
    ),
    "Breakfast & Brunch / Porridges & Granola": (
        ("porridge", 1.0), ("oatmeal", 1.0), ("haferbrei", 1.0), ("overnight oats", 1.0),
        ("granola", 1.0), ("muesli", 1.0), ("musli", 1.0), ("birchermusli", 1.0),
        ("chia pudding", 0.9), ("smoothie bowl", 0.9), ("acai bowl", 1.0),
    ),
    "Breakfast & Brunch / Brunch Pastries & Toasts": (
        ("avocado toast", 1.0), ("brunch toast", 1.0), ("tartine", 1.0), ("crostini", 0.7),
        ("muffin", 1.0), ("muffins", 1.0), ("banana bread", 1.0), ("bananenbrot", 1.0),
        ("breakfast pastry", 1.0), ("danish pastry", 1.0), ("kolache", 1.0),
    ),
    "Mains / Pasta & Noodles": (
        ("pasta", 1.0), ("spaghetti", 1.0), ("tagliatelle", 1.0), ("fettuccine", 1.0),
        ("penne", 1.0), ("rigatoni", 1.0), ("fusilli", 1.0), ("farfalle", 1.0),
        ("linguine", 1.0), ("bucatini", 1.0), ("lasagna", 1.0), ("lasagne", 1.0),
        ("ravioli", 1.0), ("tortellini", 1.0), ("gnocchi", 1.0), ("carbonara", 1.0),
        ("bolognese", 1.0), ("cacio e pepe", 1.0), ("amatriciana", 1.0), ("puttanesca", 1.0),
        ("noodles", 1.0), ("nudeln", 1.0), ("spatzle", 1.0), ("spaetzle", 1.0),
        ("kasespatzle", 1.0), ("ramen", 0.8), ("udon", 1.0), ("soba", 1.0),
        ("pad thai", 1.0), ("lo mein", 1.0), ("mac and cheese", 1.0), ("makkaroni", 1.0),
        ("pates", 1.0), ("ghagin", 1.0), ("imqarrun", 1.0),
    ),
    "Mains / Rice & Grains": (
        ("risotto", 1.0), ("paella", 1.0), ("fried rice", 1.0), ("bratreis", 1.0),
        ("biryani", 1.0), ("pilaf", 1.0), ("pilaw", 1.0), ("jambalaya", 1.0),
        ("polenta", 1.0), ("couscous", 0.9), ("bulgur", 0.8), ("farro", 0.8),
        ("quinoa", 0.8), ("barley", 0.7), ("arroz", 0.8), ("rice bowl", 1.0),
        ("donburi", 1.0), ("bibimbap", 1.0), ("congee", 0.9), ("arancini", 0.9),
    ),
    "Mains / Pizza & Flammkuchen": (
        ("pizza", 1.1), ("pizzas", 1.1), ("pizzen", 1.1), ("pizze", 1.1),
        ("flammkuchen", 1.2), ("tarte flambee", 1.2), ("tartes flambees", 1.2),
        ("flammekueche", 1.2), ("calzone", 1.1), ("stromboli", 1.0), ("pinsa", 1.1),
        ("pizzateig", 1.0), ("pizza dough", 1.0), ("margherita", 0.9), ("neapolitan", 0.8),
        ("napoletana", 0.9), ("diavola", 0.8), ("quattro formaggi", 0.9), ("flatbread pizza", 1.1),
        ("elsasser flammkuchen", 1.2),
    ),
    "Mains / Raclette & Table Sharing": (
        ("raclette", 1.2), ("raclettes", 1.2), ("raclettekase", 1.1), ("raclettekaese", 1.1),
        ("raclette cheese", 1.1), ("fromage a raclette", 1.1), ("pfannchen", 1.0),
        ("pfaennchen", 1.0), ("fondue", 1.2), ("kasefondue", 1.2), ("kaesefondue", 1.2),
        ("fonduta", 1.1), ("fondue au fromage", 1.2), ("chinoise", 1.0),
        ("tischgrill", 1.1), ("hot pot", 1.1), ("hotpot", 1.1), ("shabu shabu", 1.1),
        ("koreabbq", 1.0), ("korean bbq", 1.0), ("partyrezept", 1.0), ("partyrezepte", 1.0),
        ("partyfood", 1.0), ("party food", 1.0), ("table sharing", 1.1),
        ("sharing platter", 1.0), ("fingerfood", 0.9), ("finger food", 0.9),
        ("nachos", 0.9), ("fajitas", 0.9), ("grazing board", 1.0), ("charcuterie board", 1.0),
    ),
    "Mains / Meat & Poultry": (
        ("chicken", 0.9), ("huhn", 0.9), ("hahnchen", 0.9), ("haehnchen", 0.9),
        ("poulet", 0.9), ("pollo", 0.9), ("tigieg", 0.9), ("turkey", 0.9), ("pute", 0.9),
        ("duck", 0.9), ("ente", 0.9), ("beef", 0.9), ("steak", 1.0), ("rindfleisch", 0.9),
        ("braten", 1.0), ("roast", 0.8), ("pork", 0.9), ("schweinefleisch", 0.9),
        ("schnitzel", 1.0), ("gulasch", 0.9), ("goulash", 0.9), ("lamb", 0.9),
        ("lamm", 0.9), ("meatball", 1.0), ("meatballs", 1.0), ("frikadellen", 1.0),
        ("burger", 1.0), ("sausage", 0.8), ("bratwurst", 1.0), ("currywurst", 1.0),
        ("pulled pork", 1.0), ("ribs", 1.0), ("veal", 0.9), ("kalb", 0.9),
        ("casserole", 0.8), ("geschnetzeltes", 1.0), ("roulade", 1.0), ("ragout", 0.8),
        ("fenkata", 1.0), ("rabbit", 0.9),
    ),
    "Mains / Fish & Seafood": (
        ("salmon", 1.0), ("lachs", 1.0), ("saumon", 1.0), ("salmone", 1.0),
        ("cod", 1.0), ("kabeljau", 1.0), ("tuna", 1.0), ("thunfisch", 1.0),
        ("trout", 1.0), ("forelle", 1.0), ("sea bass", 1.0), ("dorade", 1.0),
        ("shrimp", 1.0), ("prawns", 1.0), ("garnelen", 1.0), ("gambas", 1.0),
        ("scampi", 1.0), ("lobster", 1.0), ("crab", 1.0), ("mussels", 1.0),
        ("muscheln", 1.0), ("clams", 1.0), ("squid", 1.0), ("calamari", 1.0),
        ("octopus", 1.0), ("fish", 0.9), ("fisch", 0.9), ("poisson", 0.9),
        ("pesce", 0.9), ("pescado", 0.9), ("hut", 0.9), ("seafood", 1.0),
        ("meeresfruchte", 1.0), ("fish and chips", 1.0), ("lampuki", 1.0),
    ),
    "Mains / Plant-Based & Bowls": (
        ("tofu", 1.0), ("tempeh", 1.0), ("seitan", 1.0), ("buddha bowl", 1.0),
        ("grain bowl", 1.0), ("power bowl", 1.0), ("poke bowl", 1.0), ("bowl", 0.7),
        ("falafel", 1.0), ("chickpea curry", 1.0), ("lentil curry", 1.0), ("dal", 1.0),
        ("dahl", 1.0), ("chana masala", 1.0), ("ratatouille", 1.0), ("shakshuka", 0.7),
        ("stuffed pepper", 1.0), ("gefullte paprika", 1.0), ("eggplant parmesan", 1.0),
        ("melanzane alla parmigiana", 1.0), ("vegetable curry", 1.0), ("gemusepfanne", 1.0),
        ("stir fry", 0.9), ("stir-fry", 0.9), ("vegan curry", 1.0), ("jackfruit", 1.0),
    ),
    "Mains / Sweet Mains": (
        ("griessbrei", 1.0), ("milchreis", 1.0), ("dampfnudel", 1.0), ("dampfnudeln", 1.0),
        ("germknodel", 1.0), ("germknoedel", 1.0), ("kaiserschmarrn", 1.0),
        ("kirschmichel", 1.0), ("scheiterhaufen", 1.0), ("buchteln", 1.0),
        ("apfelpfannkuchen", 1.0), ("sweet main", 1.0), ("sweet porridge", 0.8),
        ("marillenknodel", 1.0), ("zwetschgenknodel", 1.0), ("topfenknodel", 1.0),
    ),
    "Soups & Salads / Creamy & Blended Soups": (
        ("veloute", 1.1), ("cremesuppe", 1.2), ("cream soup", 1.1), ("bisque", 1.1),
        ("kurbissuppe", 1.2), ("kuerbissuppe", 1.2), ("pumpkin soup", 1.1),
        ("squash soup", 1.1), ("butternut soup", 1.1), ("tomato soup", 1.1),
        ("tomatensuppe", 1.1), ("potato soup", 1.0), ("kartoffelsuppe", 1.1),
        ("broccoli soup", 1.1), ("brokkolisuppe", 1.1), ("mushroom soup", 1.0),
        ("pilzsuppe", 1.0), ("lauchsuppe", 1.0), ("spargelsuppe", 1.1),
        ("blumenkohlsuppe", 1.1), ("vellutata", 1.1), ("crema de", 1.0),
        ("blended soup", 1.1), ("puerieren", 0.8), ("purieren", 0.8), ("immersion blender", 0.8),
        ("stabmixer", 0.8), ("soup", 0.65), ("suppe", 0.65), ("soupe", 0.65),
        ("zuppa", 0.65), ("sopa", 0.65), ("soppa", 0.65),
    ),
    "Soups & Salads / Broths & Stews": (
        ("broth", 1.0), ("stew", 1.0), ("eintopf", 1.1), ("ramen", 1.0), ("pho", 1.0),
        ("minestrone", 1.1), ("bouillabaisse", 1.1), ("gulaschsuppe", 1.1),
        ("linsensuppe", 1.1), ("erbsensuppe", 1.1), ("bohnensuppe", 1.1),
        ("huhnersuppe", 1.1), ("chicken noodle soup", 1.1), ("french onion soup", 1.1),
        ("zwiebelsuppe", 1.1), ("miso soup", 1.1), ("misosuppe", 1.1),
        ("chili con carne", 1.1), ("chili sin carne", 1.1), ("ragout", 0.8),
        ("chowder", 1.0), ("consomme", 1.1), ("kesselgulasch", 1.1), ("ribollita", 1.1),
        ("gazpacho", 1.0), ("soup", 0.65), ("suppe", 0.65), ("soupe", 0.65),
        ("zuppa", 0.65), ("sopa", 0.65), ("soppa", 0.65),
    ),
    "Soups & Salads / Warm & Roasted Salads": (
        ("warm salad", 1.1), ("roasted salad", 1.1), ("warmer salat", 1.1),
        ("ofengemuse salat", 1.1), ("roasted squash salad", 1.1), ("warm lentil salad", 1.0),
        ("salade tiede", 1.1), ("insalata tiepida", 1.1), ("ensalada templada", 1.1),
    ),
    "Soups & Salads / Fresh & Leafy Salads": (
        ("caesar salad", 1.1), ("greek salad", 1.1), ("caprese", 1.1),
        ("green salad", 1.0), ("garden salad", 1.0), ("leafy salad", 1.0),
        ("blattsalat", 1.1), ("gruner salat", 1.1), ("feld salat", 1.1), ("feldsalat", 1.1),
        ("rucola", 0.9), ("arugula salad", 1.1), ("coleslaw", 1.0), ("krautsalat", 1.0),
        ("gurkensalat", 1.0), ("cucumber salad", 1.0), ("tomatensalat", 1.0),
        ("tomato salad", 1.0), ("waldorf salad", 1.0), ("nicoise", 1.0),
        ("salad", 0.7), ("salat", 0.7), ("salade", 0.7), ("insalata", 0.7), ("ensalada", 0.7),
    ),
    "Soups & Salads / Grain & Legume Salads": (
        ("couscous salad", 1.1), ("couscoussalat", 1.1), ("tabbouleh", 1.1), ("taboule", 1.1),
        ("quinoa salad", 1.1), ("quinoasalat", 1.1), ("lentil salad", 1.1),
        ("linsensalat", 1.1), ("chickpea salad", 1.1), ("kichererbsensalat", 1.1),
        ("bean salad", 1.1), ("bohnensalat", 1.1), ("pasta salad", 1.1), ("nudelsalat", 1.1),
        ("farro salad", 1.1), ("bulgur salad", 1.1), ("bulgursalat", 1.1), ("reissalat", 1.1),
    ),
    "Sides & Starters / Appetizers & Small Plates": (
        ("bruschetta", 1.0), ("crostini", 1.0), ("antipasti", 1.0), ("tapas", 1.0),
        ("meze", 1.0), ("mezze", 1.0), ("spring roll", 1.0), ("spring rolls", 1.0),
        ("fruhlingsrolle", 1.0), ("fruehlingsrolle", 1.0), ("gyoza", 1.0), ("dumpling", 0.8), ("carpaccio", 1.0),
        ("tartare", 1.0), ("ceviche", 1.0), ("canape", 1.0), ("amuse bouche", 1.0),
        ("stuffed mushrooms", 1.0), ("deviled eggs", 1.0), ("arancini", 0.8),
        ("appetizer", 0.9), ("starter", 0.9), ("vorspeise", 0.9),
    ),
    "Sides & Starters / Vegetable Sides": (
        ("roasted broccolini", 1.1), ("charred broccolini", 1.1), ("broccolini", 1.0),
        ("roasted broccoli", 1.0), ("roasted carrots", 1.0), ("glazed carrots", 1.0),
        ("roasted vegetables", 1.0), ("ofengemuse", 1.0), ("blumenkohl", 0.8),
        ("green beans", 1.0), ("asparagus", 0.9), ("spargel", 0.9),
        ("brussels sprouts", 1.0), ("rosenkohl", 1.0), ("spinach", 0.7), ("spinat", 0.7),
        ("sauerkraut", 1.0), ("rotkohl", 1.0), ("ratatouille", 0.7), ("courgette", 0.7),
        ("zucchini", 0.7), ("gemusebeilage", 1.1), ("vegetable side", 1.1),
    ),
    "Sides & Starters / Potatoes & Dumplings": (
        ("mashed potatoes", 1.0), ("kartoffelpuree", 1.0), ("kartoffelpueree", 1.0),
        ("kartoffelbrei", 1.0), ("rosti", 1.1), ("roesti", 1.1), ("gratin dauphinois", 1.1),
        ("kartoffelgratin", 1.1), ("potato salad", 1.0), ("kartoffelsalat", 1.0),
        ("bratkartoffeln", 1.0), ("french fries", 1.0), ("pommes", 1.0),
        ("wedges", 0.9), ("ofenkartoffel", 1.0), ("knodel", 1.0), ("knoedel", 1.0),
        ("klosse", 1.0), ("semmelknodel", 1.1), ("schupfnudeln", 1.0), ("hash browns", 1.0),
        ("potato", 0.5), ("kartoffel", 0.5), ("kartoffeln", 0.5),
    ),
    "Sides & Starters / Dips & Spreads": (
        ("hummus", 1.1), ("guacamole", 1.1), ("tzatziki", 1.1), ("baba ghanoush", 1.1),
        ("muhammara", 1.1), ("aioli", 1.0), ("salsa", 0.9), ("dip", 0.9),
        ("spread", 0.9), ("aufstrich", 1.0), ("obazda", 1.1), ("krauterbutter", 1.0),
        ("herb butter", 1.0), ("tapenade", 1.1), ("bigilla", 1.1), ("rillettes", 1.0),
        ("pate", 0.9), ("krauterquark", 1.0),
    ),
    "Desserts / Cakes & Tortes": (
        ("cake", 1.0), ("cakes", 1.0), ("kuchen", 1.0), ("torte", 1.0), ("torten", 1.0),
        ("cheesecake", 1.1), ("kasekuchen", 1.1), ("brownie", 1.0), ("brownies", 1.0),
        ("blondie", 1.0), ("cupcake", 1.0), ("cupcakes", 1.0), ("gateau", 1.0),
        ("schwarzwalder", 1.1), ("sachertorte", 1.1),
        ("apfelkuchen", 1.1), ("schokoladenkuchen", 1.1), ("marmorkuchen", 1.1),
        ("carrot cake", 1.1), ("rublitorte", 1.1), ("rueblitorte", 1.1), ("pound cake", 1.0),
        ("sponge cake", 1.0), ("biskuitrolle", 1.0), ("madeleine", 0.9),
    ),
    "Desserts / Cookies & Biscuits": (
        ("cookie", 0.95), ("cookies", 0.95), ("biscuit", 0.95), ("biscuits", 0.95),
        ("keks", 0.95), ("kekse", 0.95), ("platzchen", 0.95), ("plaetzchen", 0.95),
        ("hildabrotchen", 1.0), ("guetzli", 0.95), ("sable", 0.95), ("biscotti", 0.95),
        ("galleta", 0.95), ("biskuttini", 0.95), ("shortbread", 0.95),
    ),
    "Desserts / Puddings & Sweet Porridges": (
        ("pudding", 1.0), ("panna cotta", 1.1), ("creme brulee", 1.1), ("mousse", 1.0),
        ("tiramisu", 1.1), ("flan", 1.0), ("custard", 1.0), ("griessbrei", 1.0),
        ("milchreis", 1.0), ("rice pudding", 1.1), ("rot grutze", 1.0), ("rote grutze", 1.1),
        ("curd", 0.9), ("zabaione", 1.0), ("posset", 1.0), ("clafoutis", 1.0),
    ),
    "Desserts / Pies & Tarts": (
        ("pie", 1.0), ("tart", 1.0), ("tarts", 1.0), ("tarte", 1.0), ("tartelettes", 1.0),
        ("crostata", 1.1), ("apple pie", 1.1), ("apfeltarte", 1.1), ("lemon tart", 1.1),
        ("zitronentarte", 1.1), ("pecan pie", 1.1), ("pumpkin pie", 1.1), ("crumble", 1.0),
        ("cobbler", 1.0), ("apfelstrudel", 1.1), ("linzertorte", 1.1),
    ),
    "Desserts / Frozen & Fruit Desserts": (
        ("ice cream", 1.1), ("eis", 0.8), ("gelato", 1.1), ("sorbet", 1.1),
        ("granita", 1.1), ("parfait", 1.0), ("semifreddo", 1.1), ("popsicle", 1.0),
        ("fruit salad", 1.0), ("obstsalat", 1.0), ("compote", 1.0), ("kompott", 1.0),
        ("poached pears", 1.0), ("bratapfel", 1.0), ("affogato", 1.0),
    ),
    "Drinks / Coffee & Tea": (
        ("coffee", 1.0), ("kaffee", 1.0), ("espresso", 1.0), ("latte", 1.0),
        ("cappuccino", 1.0), ("cold brew", 1.1), ("iced coffee", 1.1), ("eiskaffee", 1.1),
        ("tea", 1.0), ("tee", 1.0), ("chai", 1.0), ("matcha", 1.0), ("hot chocolate", 1.0),
        ("kakao", 0.8), ("infusion", 0.8),
    ),
    "Drinks / Smoothies & Lemonades": (
        ("smoothie", 1.1), ("lemonade", 1.1), ("limonade", 1.1), ("juice", 1.0),
        ("saft", 0.9), ("milkshake", 1.1), ("lassi", 1.1), ("iced tea", 1.1),
        ("eistee", 1.1), ("horchata", 1.1), ("agua fresca", 1.1), ("schorle", 1.0),
    ),
    "Drinks / Cocktails & Mocktails": (
        ("cocktail", 1.1), ("mocktail", 1.1), ("spritz", 1.1), ("mojito", 1.1),
        ("margarita", 1.1), ("negroni", 1.1), ("martini", 1.1), ("sangria", 1.1),
        ("gin tonic", 1.1), ("mulled wine", 1.1), ("gluhwein", 1.1), ("gluehwein", 1.1),
        ("punsch", 1.1), ("punch", 1.0), ("daiquiri", 1.1), ("aperol", 1.1),
    ),
    "Drinks / Fermented & Infused Drinks": (
        ("kombucha", 1.1), ("kefir", 1.0), ("kvass", 1.1), ("shrub", 1.0),
        ("ginger beer", 1.1), ("tepache", 1.1), ("likor", 1.0), ("liqueur", 1.0),
        ("infused water", 1.0), ("holunderblutensirup", 1.1), ("syrup", 0.8), ("sirup", 0.8),
    ),
    "Pantry & Sauces / Sauces & Dressings": (
        ("sauce", 0.9), ("sosse", 0.9), ("vinaigrette", 1.1), ("dressing", 1.0),
        ("pesto", 1.1), ("mayonnaise", 1.1), ("mayo", 1.0), ("bechamel", 1.1),
        ("hollandaise", 1.1), ("gravy", 1.0), ("bratensosse", 1.1), ("marinade", 1.0),
        ("chimichurri", 1.1), ("tahini sauce", 1.1), ("ketchup", 1.1), ("bbq sauce", 1.1),
        ("ragu", 0.7), ("sugo", 0.9), ("marinara", 1.0),
    ),
    "Pantry & Sauces / Preserves & Ferments": (
        ("jam", 1.0), ("jelly", 1.0), ("marmelade", 1.0), ("konfiture", 1.0),
        ("marmalade", 1.0), ("gelee", 1.0), ("chutney", 1.1), ("pickle", 1.0),
        ("pickled", 1.0), ("eingelegt", 1.0), ("kimchi", 1.1), ("ferment", 0.9),
        ("relish", 1.0), ("confiture", 1.0), ("compote", 0.7), ("quittengelee", 1.2),
        ("apfelmus", 1.0), ("curd", 0.8),
    ),
    "Pantry & Sauces / Stocks & Broths": (
        ("vegetable stock", 1.1), ("chicken stock", 1.1), ("beef stock", 1.1),
        ("gemusebruhe", 1.1), ("huhnerbruhe", 1.1), ("rinderbruhe", 1.1),
        ("bone broth", 1.1), ("dashi", 1.1), ("fond", 1.0), ("bouillon", 1.0),
        ("stock", 0.8), ("bruhe", 0.8),
    ),
    "Pantry & Sauces / Spices & Infused Oils": (
        ("spice blend", 1.1), ("spice mix", 1.1), ("gewurzmischung", 1.1), ("rub", 0.9),
        ("ras el hanout", 1.1), ("garam masala", 1.1), ("zaatar", 1.1), ("za'atar", 1.1),
        ("dukkah", 1.1), ("curry powder", 1.1), ("chili oil", 1.1), ("garlic oil", 1.1),
        ("knoblauchol", 1.1), ("herb oil", 1.1), ("krauterol", 1.1), ("infused oil", 1.1),
        ("ghee", 1.0), ("vanilleextrakt", 1.1), ("vanilla extract", 1.1),
    ),
}

_COMPILED_SUBCAT_RULES: dict[str, tuple[tuple[re.Pattern[str], float], ...]] = {
    path: tuple(
        (re.compile(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])"), weight)
        for kw, weight in rules
    )
    for path, rules in _SUBCAT_KEYWORD_RULES.items()
}


def _is_canonical_full_path(raw: str) -> str:
    """Return canonical ``Parent / Subcategory`` if *raw* already names a valid tree entry."""
    text = str(raw or "").strip()
    if not text or ("/" not in text and "›" not in text):
        return ""
    parent, sub = split_category_path(text)
    if not parent or not sub:
        return ""
    valid_subs = _VALID_PARENT_SUBS.get(parent.lower())
    if valid_subs and sub.lower() in valid_subs:
        return format_category_path(parent, sub, sep=" / ")
    return ""


def _extract_raw_category_tokens(raw: Any) -> list[str]:
    if raw is None:
        return []
    is_seq = isinstance(raw, (list, tuple))
    items = list(raw) if is_seq else [raw]
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        if item is None:
            continue
        if isinstance(item, dict):
            s = str(item.get("@value") or item.get("name") or "").strip()
        else:
            s = str(item).strip()
        if not s:
            continue
        parts = [s] if is_seq else re.split(r"[,;]", s)
        for part in parts:
            clean = part.strip()
            if clean and clean.lower() not in seen:
                seen.add(clean.lower())
                out.append(clean)
    return out


def _extract_instruction_snippet(raw_instructions: Any, *, max_chars: int = 600) -> str:
    chunks: list[str] = []
    total = 0

    def _visit(node: Any) -> None:
        nonlocal total
        if total >= max_chars or node is None:
            return
        if isinstance(node, str):
            txt = node.strip()
            if txt:
                chunks.append(txt)
                total += len(txt) + 1
        elif isinstance(node, list):
            for el in node:
                _visit(el)
        elif isinstance(node, dict):
            for key in ("name", "text"):
                val = node.get(key)
                if isinstance(val, str) and val.strip():
                    chunks.append(val.strip())
                    total += len(val) + 1
            if "itemListElement" in node:
                _visit(node["itemListElement"])

    _visit(raw_instructions)
    return " ".join(chunks)[:max_chars]


def _extract_keywords_tokens(raw: Any) -> list[str]:
    if raw is None:
        return []
    items = list(raw) if isinstance(raw, (list, tuple)) else [raw]
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        if item is None:
            continue
        s = str(item.get("@value") or item.get("name") or "").strip() if isinstance(item, dict) else str(item).strip()
        if not s:
            continue
        parts = [s] if isinstance(raw, (list, tuple)) else s.split(",")
        for part in parts:
            clean = part.strip()
            if clean and clean.lower() not in seen:
                seen.add(clean.lower())
                out.append(clean)
    return out


def infer_recipe_categories(
    schema_dict: dict[str, Any],
    *,
    max_categories: int = 2,
) -> list[str]:
    """Infer 1..``max_categories`` canonical ``Parent / Subcategory`` paths for a recipe.

    Existing exact canonical ``Parent / Subcategory`` values are preserved verbatim.
    External/multilingual category tokens (EN/DE/FR/IT/ES/MT) and recipe content are
    scored across the full canonical category tree.
    """
    limit = max(1, int(max_categories or 1))
    raw_cats = _extract_raw_category_tokens(schema_dict.get("recipeCategory"))
    exact_canonical: list[str] = []
    exact_seen: set[str] = set()
    for tok in raw_cats:
        canon = _is_canonical_full_path(tok)
        if canon and canon.lower() not in exact_seen:
            exact_seen.add(canon.lower())
            exact_canonical.append(canon)
    if exact_canonical:
        return exact_canonical[:limit]

    top_hints: list[str] = []
    top_hint_set: set[str] = set()
    direct_hints: set[str] = set()
    raw_kw = _extract_keywords_tokens(schema_dict.get("keywords"))
    for tok in raw_cats:
        folded = _ascii_fold_cat(tok)
        if folded in _EXTERNAL_TOP_LEVEL_HINTS:
            hint_parent = _EXTERNAL_TOP_LEVEL_HINTS[folded]
            if hint_parent not in top_hint_set:
                top_hint_set.add(hint_parent)
                top_hints.append(hint_parent)
        if folded in _DIRECT_CATEGORY_HINTS:
            direct_hints.add(_DIRECT_CATEGORY_HINTS[folded])
    for tok in raw_kw:
        folded = _ascii_fold_cat(tok)
        if folded in _DIRECT_CATEGORY_HINTS:
            direct_hints.add(_DIRECT_CATEGORY_HINTS[folded])

    # Build weighted ASCII-folded fields
    alt_names = schema_dict.get("alternateName")
    alt_list = [str(x) for x in alt_names] if isinstance(alt_names, list) else ([str(alt_names)] if alt_names else [])
    title_text = _ascii_fold_cat(" ".join([str(schema_dict.get("name") or ""), *alt_list]))

    cuisine_raw = schema_dict.get("recipeCuisine")
    cuisine_list = [str(x) for x in cuisine_raw] if isinstance(cuisine_raw, list) else ([str(cuisine_raw)] if cuisine_raw else [])
    meta_text = _ascii_fold_cat(" ".join([*raw_cats, *raw_kw, *cuisine_list]))

    ings_raw = schema_dict.get("recipeIngredient")
    if isinstance(ings_raw, str):
        ings_list = [ln for ln in ings_raw.splitlines() if ln.strip()]
    elif isinstance(ings_raw, list):
        ings_list = [str(i) for i in ings_raw if i is not None]
    else:
        ings_list = []
    ing_text = _ascii_fold_cat(" ".join(ings_list))

    desc_text = str(schema_dict.get("description") or "")
    inst_text = _extract_instruction_snippet(schema_dict.get("recipeInstructions"), max_chars=600)
    body_text = _ascii_fold_cat(f"{desc_text} {inst_text}")

    fields = (
        (title_text, 6.0),
        (meta_text, 3.0),
        (ing_text, 1.5),
        (body_text, 1.0),
    )

    scores: dict[str, float] = {}
    for path, compiled in _COMPILED_SUBCAT_RULES.items():
        parent, _sub = split_category_path(path)
        score = 0.0
        for pat, mult in compiled:
            for field_text, field_weight in fields:
                if field_text and pat.search(field_text):
                    score += field_weight * mult
        if path in direct_hints:
            score += 4.0
        if score > 0.0 and parent in top_hint_set:
            score += 2.5
        if score > 0.0:
            scores[path] = score

    # Prefer Bread & Baking / Cookies & Biscuits over Desserts / Cookies & Biscuits
    # unless Desserts was explicitly signaled in category hints.
    bread_cookies = "Bread & Baking / Cookies & Biscuits"
    dessert_cookies = "Desserts / Cookies & Biscuits"
    if bread_cookies in scores and dessert_cookies in scores:
        if "Desserts" in top_hint_set and "Bread & Baking" not in top_hint_set:
            scores.pop(bread_cookies, None)
        else:
            scores.pop(dessert_cookies, None)

    ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
    if not ranked or ranked[0][1] < 4.0:
        if top_hints:
            return top_hints[:limit]
        return ["Mains"]

    top_path, top_score = ranked[0]
    selected = [top_path]
    for path, score in ranked[1:]:
        if len(selected) >= limit:
            break
        if score >= 6.0 and score >= 0.65 * top_score:
            selected.append(path)
    return selected


def apply_auto_categories(
    schema_dict: dict[str, Any],
    *,
    max_categories: int = 2,
) -> dict[str, Any]:
    """Return a shallow copy of *schema_dict* with canonical auto-assigned ``recipeCategory``.

    Non-canonical original ``recipeCategory`` tokens (e.g. ``"Dinner"``, ``"Hauptgericht"``)
    are preserved inside ``keywords`` (deduplicated) so original labels stay searchable.
    """
    out = dict(schema_dict)
    raw_cats = _extract_raw_category_tokens(out.get("recipeCategory"))
    assigned = infer_recipe_categories(out, max_categories=max_categories)
    out["recipeCategory"] = assigned[0] if len(assigned) == 1 else assigned

    assigned_lower = {c.lower() for c in assigned}
    extras: list[str] = []
    for tok in raw_cats:
        if _is_canonical_full_path(tok):
            continue
        if tok.lower() in assigned_lower:
            continue
        extras.append(tok)

    if extras:
        existing_kw = out.get("keywords")
        kw_list = _extract_keywords_tokens(existing_kw)
        kw_seen = {k.lower() for k in kw_list}
        for tok in extras:
            if tok.lower() not in kw_seen:
                kw_seen.add(tok.lower())
                kw_list.append(tok)
        if isinstance(existing_kw, list):
            out["keywords"] = kw_list
        else:
            out["keywords"] = ", ".join(kw_list)
    return out


def _is_recipe_type(val: Any) -> bool:
    for item in _as_list(val):
        if _strip_schema_prefix(str(item)) == "Recipe":
            return True
    return False


def _extract_diet_label(val: Any) -> str:
    short = _strip_schema_prefix(str(val or "")).strip()
    if short in DIET_URI_TO_LABEL:
        return DIET_URI_TO_LABEL[short]
    low = short.lower()
    if low in DIET_LABEL_TO_URI:
        canonical = _strip_schema_prefix(DIET_LABEL_TO_URI[low])
        return DIET_URI_TO_LABEL.get(canonical, low)
    return short.replace("Diet", "").strip().lower()


def _diet_to_schema_uri(label: str) -> str:
    s = str(label or "").strip()
    if s.startswith(("https://schema.org/", "http://schema.org/")):
        return s.replace("http://schema.org/", "https://schema.org/", 1)
    low = s.lower()
    if low in DIET_LABEL_TO_URI:
        return DIET_LABEL_TO_URI[low]
    if s in DIET_URI_TO_LABEL:
        return f"https://schema.org/{s}"
    return s


def _parse_rating_value(val: Any) -> float | None:
    if val is None:
        return None
    if isinstance(val, dict):
        return _parse_rating_value(val.get("ratingValue"))
    if isinstance(val, list) and val:
        return _parse_rating_value(val[0])
    try:
        num = float(str(val).strip().replace(",", "."))
        return max(0.0, min(5.0, num))
    except ValueError:
        return None


def _normalize_kcal_string(val: str) -> str:
    s = str(val or "").strip()
    if re.search(r"\bcalories?\b", s, re.IGNORECASE):
        return re.sub(r"\bcalories?\b", "kcal", s, flags=re.IGNORECASE).strip()
    if re.fullmatch(r"\d+(?:[.,]\d+)?", s):
        return f"{s} kcal"
    return s


def _to_schema_calories(val: str) -> str:
    s = str(val or "").strip()
    if not s:
        return ""
    if re.search(r"\bcalories?\b", s, re.IGNORECASE):
        return s
    if re.search(r"\bkcal\b", s, re.IGNORECASE):
        return re.sub(r"\bkcal\b", "calories", s, flags=re.IGNORECASE).strip()
    if re.fullmatch(r"\d+(?:[.,]\d+)?", s):
        return f"{s} calories"
    return s


def detect_recipe_format(
    raw: str,
    *,
    filename: str | None = None,
    explicit_format: str | None = None,
) -> str:
    """Detect or normalize a recipe serialization format."""
    if explicit_format:
        norm = _FORMAT_ALIASES.get(str(explicit_format).strip().lower())
        if norm and norm != "auto":
            return norm

    if filename:
        ext = Path(filename).suffix.lower()
        if ext in _EXT_TO_FORMAT:
            return _EXT_TO_FORMAT[ext]

    text = str(raw or "").lstrip("\ufeff").strip()
    if not text:
        return "none"

    if text.startswith(("{", "[")):
        return "json-ld"
    if re.search(r'<script[^>]+type=["\']application/ld\+json["\']', text, re.IGNORECASE):
        return "json-ld"
    if re.search(r"<rdf:RDF\b", text, re.IGNORECASE) or (
        "xmlns:rdf=" in text and "schema.org" in text
    ):
        return "rdfxml"
    if re.search(r"(?:^|\n)\s*(?:@prefix|PREFIX|@base|BASE)\s+", text, re.IGNORECASE):
        return "turtle"
    if re.search(r"\bitemscope\b", text, re.IGNORECASE) and re.search(
        r"\bitemtype\s*=", text, re.IGNORECASE
    ):
        return "microdata"
    if re.search(r"\btypeof\s*=", text, re.IGNORECASE) and re.search(
        r"\b(?:vocab|property)\s*=", text, re.IGNORECASE
    ):
        return "rdfa"
    if re.search(r"^(?:<[^>]+>|_:\S+)\s+<[^>]+>\s+", text, re.MULTILINE) and text.rstrip().endswith("."):
        return "nt"
    if re.search(r"<(?:div|article|section|h[1-6]|ul|ol|p)\b", text, re.IGNORECASE):
        return "none"
    if re.search(r"schema\.org/Recipe", text, re.IGNORECASE) and "\n" in text:
        return "turtle"
    return "none"


# ---------------------------------------------------------------------------
# 1. JSON-LD Parser
# ---------------------------------------------------------------------------
def _find_recipe_in_json(obj: Any) -> dict[str, Any] | None:
    if isinstance(obj, dict):
        if _is_recipe_type(obj.get("@type")):
            return dict(obj)
        graph = obj.get("@graph")
        if isinstance(graph, list):
            for entry in graph:
                found = _find_recipe_in_json(entry)
                if found is not None:
                    return found
        return None
    if isinstance(obj, list):
        for entry in obj:
            found = _find_recipe_in_json(entry)
            if found is not None:
                return found
    return None


def parse_jsonld_recipe(raw: str) -> dict[str, Any]:
    """Parse a ``schema.org/Recipe`` from raw JSON-LD or HTML ``<script type='application/ld+json'>``."""
    text = str(raw or "").lstrip("\ufeff").strip()
    candidates: list[str] = []
    if "<script" in text.lower():
        soup = BeautifulSoup(text, "html.parser")
        for script in soup.find_all("script"):
            stype = str(script.get("type") or "").lower()
            if "ld+json" in stype and script.string:
                candidates.append(script.string.strip())
    if not candidates:
        candidates.append(text)

    for chunk in candidates:
        if not chunk:
            continue
        data = json.loads(chunk)
        found = _find_recipe_in_json(data)
        if found is not None:
            return found
        if isinstance(data, dict) and data.get("name"):
            out = dict(data)
            out.setdefault("@context", SCHEMA_CONTEXT)
            out.setdefault("@type", "Recipe")
            return out
    raise ValueError("No schema.org/Recipe object found in JSON-LD input.")


# ---------------------------------------------------------------------------
# 2. Microdata Parser
# ---------------------------------------------------------------------------
def _tag_value(tag: Tag) -> str:
    name = (tag.name or "").lower()
    if name in ("meta",):
        return str(tag.get("content") or "").strip()
    if name in ("time", "data"):
        for attr in ("datetime", "value", "content"):
            if tag.get(attr):
                return str(tag.get(attr)).strip()
    if name in ("img", "audio", "video", "source"):
        return str(tag.get("src") or tag.get("content") or "").strip()
    if name in ("a", "link"):
        return str(tag.get("href") or tag.get("content") or tag.get_text(" ", strip=True)).strip()
    if tag.get("content"):
        return str(tag.get("content")).strip()
    return " ".join(tag.get_text(" ", strip=True).split())


def _append_prop(target: dict[str, Any], key: str, value: Any) -> None:
    if value is None or value == "":
        return
    if key not in target:
        target[key] = value
    elif isinstance(target[key], list):
        target[key].append(value)
    else:
        target[key] = [target[key], value]


def _extract_microdata_scope(scope: Tag) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    itype = scope.get("itemtype")
    if itype:
        types = [_strip_schema_prefix(t) for t in str(itype).split() if t.strip()]
        if types:
            obj["@type"] = types[0] if len(types) == 1 else types
    if scope.get("itemid"):
        obj["@id"] = str(scope.get("itemid")).strip()

    def walk(parent: Tag) -> None:
        for child in parent.children:
            if not isinstance(child, Tag):
                continue
            prop_attr = child.get("itemprop")
            has_scope = child.has_attr("itemscope")
            if prop_attr:
                val: Any = _extract_microdata_scope(child) if has_scope else _tag_value(child)
                for p in str(prop_attr).split():
                    pname = _strip_schema_prefix(p)
                    if pname:
                        _append_prop(obj, pname, val)
                if has_scope:
                    continue
            if has_scope:
                continue
            walk(child)

    walk(scope)
    return obj


def parse_microdata_recipe(raw: str) -> dict[str, Any]:
    """Parse a ``schema.org/Recipe`` from HTML Microdata markup."""
    soup = BeautifulSoup(str(raw or ""), "html.parser")
    recipe_tag: Tag | None = None
    for el in soup.find_all(attrs={"itemscope": True}):
        itype = str(el.get("itemtype") or "")
        if "Recipe" in itype:
            recipe_tag = el
            break
    if recipe_tag is None:
        raise ValueError("No itemscope itemtype='https://schema.org/Recipe' found in Microdata input.")
    data = _extract_microdata_scope(recipe_tag)
    data["@context"] = SCHEMA_CONTEXT
    data.setdefault("@type", "Recipe")
    return data


# ---------------------------------------------------------------------------
# 3. RDFa Parser
# ---------------------------------------------------------------------------
def _extract_rdfa_scope(scope: Tag) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    typeof = scope.get("typeof")
    if typeof:
        types = [_strip_schema_prefix(t) for t in str(typeof).split() if t.strip()]
        if types:
            obj["@type"] = types[0] if len(types) == 1 else types
    if scope.get("resource") and not (scope.get("property") or scope.get("rel")):
        obj["@id"] = str(scope.get("resource")).strip()

    def walk(parent: Tag) -> None:
        for child in parent.children:
            if not isinstance(child, Tag):
                continue
            prop_attr = child.get("property") or child.get("rel")
            has_typeof = bool(child.get("typeof"))
            if prop_attr:
                if has_typeof:
                    val: Any = _extract_rdfa_scope(child)
                elif child.get("resource"):
                    val = str(child.get("resource")).strip()
                elif child.get("href") and (child.name or "").lower() in ("a", "link") and not child.get_text(strip=True):
                    val = str(child.get("href")).strip()
                elif child.get("src") and (child.name or "").lower() == "img":
                    val = str(child.get("src")).strip()
                elif child.get("href") and _strip_schema_prefix(str(prop_attr)) == "suitableForDiet":
                    val = str(child.get("href")).strip()
                else:
                    val = _tag_value(child)
                for p in str(prop_attr).split():
                    pname = _strip_schema_prefix(p)
                    if pname:
                        _append_prop(obj, pname, val)
                if has_typeof:
                    continue
            if has_typeof:
                continue
            walk(child)

    walk(scope)
    return obj


def parse_rdfa_recipe(raw: str) -> dict[str, Any]:
    """Parse a ``schema.org/Recipe`` from HTML RDFa markup."""
    soup = BeautifulSoup(str(raw or ""), "html.parser")
    recipe_tag: Tag | None = None
    for el in soup.find_all(attrs={"typeof": True}):
        tval = str(el.get("typeof") or "")
        if any(_strip_schema_prefix(tok) == "Recipe" for tok in tval.split()):
            recipe_tag = el
            break
    if recipe_tag is None:
        raise ValueError("No typeof='Recipe' element found in RDFa input.")
    data = _extract_rdfa_scope(recipe_tag)
    data["@context"] = SCHEMA_CONTEXT
    data.setdefault("@type", "Recipe")
    return data


# ---------------------------------------------------------------------------
# 4. W3C RDF Parser (via rdflib: Turtle, RDF/XML, N-Triples, N3, TriG, N-Quads)
# ---------------------------------------------------------------------------
def _rdf_node_to_py(g: Graph, node: Any, seen: set[Any]) -> Any:
    if isinstance(node, Literal):
        py_val = node.toPython()
        if isinstance(py_val, (int, float, bool, str)):
            return py_val
        return str(node)
    if isinstance(node, URIRef):
        s = str(node)
        if s.startswith(("https://schema.org/", "http://schema.org/")):
            # Keep full URI if it is a RestrictedDiet enum; return short text only when not needed
            if (node, None, None) in g or any(g.triples((node, None, None))):
                if node not in seen:
                    return _rdf_subject_to_dict(g, node, seen)
            return s
        if node not in seen and any(g.triples((node, None, None))):
            return _rdf_subject_to_dict(g, node, seen)
        return s
    if isinstance(node, BNode):
        # Detect RDF Collection (rdf:first / rdf:rest)
        if (node, RDF.first, None) in g:
            try:
                col = Collection(g, node)
                return [_rdf_node_to_py(g, item, seen) for item in col]
            except Exception:
                pass
        if node in seen:
            return str(node)
        return _rdf_subject_to_dict(g, node, seen)
    return str(node)


def _rdf_subject_to_dict(g: Graph, subj: Any, seen: set[Any]) -> dict[str, Any]:
    local_seen = set(seen)
    local_seen.add(subj)
    out: dict[str, Any] = {}
    if isinstance(subj, URIRef):
        out["@id"] = str(subj)
    types: list[str] = []
    for o in g.objects(subj, RDF.type):
        types.append(_strip_schema_prefix(str(o)))
    if types:
        out["@type"] = types[0] if len(types) == 1 else types

    for p, o in g.predicate_objects(subj):
        if p == RDF.type:
            continue
        pname = _strip_schema_prefix(str(p))
        val = _rdf_node_to_py(g, o, local_seen)
        if isinstance(val, list) and pname in ("recipeIngredient", "recipeInstructions", "tool", "suitableForDiet", "keywords", "hasPart", "image"):
            for item in val:
                _append_prop(out, pname, item)
        else:
            _append_prop(out, pname, val)

    # Sort ordered instruction lists by schema:position when present
    if "recipeInstructions" in out and isinstance(out["recipeInstructions"], list):
        items = out["recipeInstructions"]
        if any(isinstance(it, dict) and "position" in it for it in items):
            out["recipeInstructions"] = sorted(
                items,
                key=lambda x: float(x.get("position", 99999)) if isinstance(x, dict) else 99999,
            )
    if "itemListElement" in out and isinstance(out["itemListElement"], list):
        items = out["itemListElement"]
        if any(isinstance(it, dict) and "position" in it for it in items):
            out["itemListElement"] = sorted(
                items,
                key=lambda x: float(x.get("position", 99999)) if isinstance(x, dict) else 99999,
            )
    return out


def parse_rdf_recipe(raw: str, rdf_format: str = "rdf") -> dict[str, Any]:
    """Parse a ``schema.org/Recipe`` from Turtle, RDF/XML, N-Triples, N3, TriG, or N-Quads via ``rdflib``."""
    g = Graph()
    text = str(raw or "").lstrip("\ufeff")
    if rdf_format == "rdf":
        guessed = detect_recipe_format(text)
        fmt_key = _RDF_FORMAT_MAP.get(guessed, "turtle")
    else:
        fmt_key = _RDF_FORMAT_MAP.get(rdf_format, rdf_format)

    try:
        g.parse(data=text, format=fmt_key)
    except Exception:
        # Try alternate common RDF syntaxes if generic format was requested
        parsed = False
        if rdf_format == "rdf":
            for alt in ("xml", "nt", "n3", "trig", "turtle"):
                if alt == fmt_key:
                    continue
                try:
                    g = Graph()
                    g.parse(data=text, format=alt)
                    parsed = True
                    break
                except Exception:
                    continue
        if not parsed:
            raise

    recipe_subj = None
    for target_type in (_SCHEMA_HTTPS_NS.Recipe, _SCHEMA_HTTP_NS.Recipe):
        for s in g.subjects(RDF.type, target_type):
            recipe_subj = s
            break
        if recipe_subj is not None:
            break
    if recipe_subj is None:
        raise ValueError("No rdf:type schema:Recipe triple found in RDF input.")

    data = _rdf_subject_to_dict(g, recipe_subj, set())
    data["@context"] = SCHEMA_CONTEXT
    data.setdefault("@type", "Recipe")
    return data


# ---------------------------------------------------------------------------
# 5. Without Markup Parser (Plain HTML or Plain Text)
# ---------------------------------------------------------------------------
def _parse_plain_text_recipe(raw: str) -> dict[str, Any]:
    lines = [ln.rstrip() for ln in str(raw or "").splitlines()]
    data: dict[str, Any] = {"@context": SCHEMA_CONTEXT, "@type": "Recipe"}
    section = ""
    ingredients: list[str] = []
    steps: list[dict[str, Any]] = []
    tools: list[dict[str, Any]] = []
    nutrition: dict[str, Any] = {"@type": "NutritionInformation"}
    desc_lines: list[str] = []

    header_re = re.compile(r"^\s*([A-Za-z][A-Za-z ]{1,24})\s*:\s*(.*)$")
    for raw_ln in lines:
        ln = raw_ln.strip()
        if not ln:
            continue
        low = ln.lower().rstrip(":")
        if low in ("ingredients", "ingredient"):
            section = "ingredients"
            continue
        if low in ("instructions", "directions", "method", "steps", "preparation"):
            section = "steps"
            continue
        if low in ("equipment", "tools", "utensils"):
            section = "tools"
            continue
        if low in ("nutrition", "nutrition facts", "nutrition information"):
            section = "nutrition"
            continue

        if section == "ingredients":
            item = re.sub(r"^[-*•]\s+", "", ln)
            if item:
                ingredients.append(item)
            continue
        if section == "steps":
            item = re.sub(r"^(?:\d+[.)]\s*|[-*•]\s+)", "", ln)
            if item:
                steps.append({"@type": "HowToStep", "text": item})
            continue
        if section == "tools":
            item = re.sub(r"^[-*•]\s+", "", ln)
            if item:
                tools.append({"@type": "HowToTool", "name": item})
            continue
        if section == "nutrition":
            m_n = re.match(r"^([^:|]+)[:|]\s*(.+)$", ln)
            if m_n:
                nk = m_n.group(1).strip().lower()
                nv = m_n.group(2).strip()
                sk = NUTRITION_LABEL_TO_SCHEMA.get(nk)
                if sk:
                    nutrition[sk] = nv
                elif nk in ("serving size", "servingsize"):
                    nutrition["servingSize"] = nv
            continue

        hm = header_re.match(ln)
        if hm:
            key = hm.group(1).strip().lower()
            val = hm.group(2).strip()
            if key in ("name", "title", "recipe"):
                data["name"] = val
            elif key in ("description", "summary"):
                data["description"] = val
            elif key in ("author", "by"):
                data["author"] = {"@type": "Person", "name": val}
            elif key in ("yield", "servings", "serves"):
                data["recipeYield"] = val
            elif key in ("prep", "prep time", "preptime"):
                pm = parse_duration_minutes(val)
                data["prepTime"] = format_iso_duration(pm) or val
            elif key in ("cook", "cook time", "cooktime"):
                cm = parse_duration_minutes(val)
                data["cookTime"] = format_iso_duration(cm) or val
            elif key in ("total", "total time", "totaltime"):
                tm = parse_duration_minutes(val)
                data["totalTime"] = format_iso_duration(tm) or val
            elif key in ("category", "course"):
                cats = normalize_recipe_categories(val)
                if len(cats) == 1:
                    data["recipeCategory"] = cats[0]
                elif cats:
                    data["recipeCategory"] = cats
            elif key == "cuisine":
                data["recipeCuisine"] = val
            elif key in ("keywords", "tags"):
                data["keywords"] = val
            elif key in ("diet", "diets"):
                data["suitableForDiet"] = [_diet_to_schema_uri(d.strip()) for d in val.split(",") if d.strip()]
            elif key in ("date", "published", "datepublished"):
                data["datePublished"] = val
            elif key == "image":
                data["image"] = val
            continue

        if "name" not in data:
            data["name"] = ln
        else:
            desc_lines.append(ln)

    if desc_lines and "description" not in data:
        data["description"] = " ".join(desc_lines)
    if ingredients:
        data["recipeIngredient"] = ingredients
    if steps:
        data["recipeInstructions"] = steps
    if tools:
        data["tool"] = tools
    if len(nutrition) > 1:
        data["nutrition"] = nutrition
    data.setdefault("name", "Untitled Recipe")
    return data


def parse_without_markup_recipe(raw: str) -> dict[str, Any]:
    """Parse a recipe from plain HTML without schema markup or from plain text."""
    text = str(raw or "").lstrip("\ufeff").strip()
    if not re.search(r"<(?:div|article|section|h[1-6]|ul|ol|p)\b", text, re.IGNORECASE):
        return _parse_plain_text_recipe(text)

    soup = BeautifulSoup(text, "html.parser")
    data: dict[str, Any] = {"@context": SCHEMA_CONTEXT, "@type": "Recipe"}
    heading = soup.find(["h1", "h2"])
    if heading is not None:
        data["name"] = heading.get_text(" ", strip=True)
    img = soup.find("img")
    if img is not None and img.get("src"):
        img_obj: dict[str, Any] = {"@type": "ImageObject", "url": str(img.get("src")).strip()}
        if img.get("alt"):
            img_obj["caption"] = str(img.get("alt")).strip()
        data["image"] = img_obj

    for p in soup.find_all("p"):
        ptxt = " ".join(p.get_text(" ", strip=True).split())
        if not ptxt:
            continue
        m_prep = re.search(r"prep(?:\s*time)?\s*:\s*([^|•·\n]+)", ptxt, re.IGNORECASE)
        m_cook = re.search(r"cook(?:\s*time)?\s*:\s*([^|•·\n]+)", ptxt, re.IGNORECASE)
        m_tot = re.search(r"total(?:\s*time)?\s*:\s*([^|•·\n]+)", ptxt, re.IGNORECASE)
        m_yld = re.search(r"(?:yield|servings|serves)\s*:\s*([^|•·\n]+)", ptxt, re.IGNORECASE)
        m_auth = re.search(r"\bby\s+([^|•·\n]+)", ptxt, re.IGNORECASE)
        matched_meta = False
        if m_prep:
            pm = parse_duration_minutes(m_prep.group(1).strip())
            data["prepTime"] = format_iso_duration(pm) or m_prep.group(1).strip()
            matched_meta = True
        if m_cook:
            cm = parse_duration_minutes(m_cook.group(1).strip())
            data["cookTime"] = format_iso_duration(cm) or m_cook.group(1).strip()
            matched_meta = True
        if m_tot:
            tm = parse_duration_minutes(m_tot.group(1).strip())
            data["totalTime"] = format_iso_duration(tm) or m_tot.group(1).strip()
            matched_meta = True
        if m_yld:
            data["recipeYield"] = m_yld.group(1).strip()
            matched_meta = True
        if m_auth and "author" not in data:
            data["author"] = {"@type": "Person", "name": m_auth.group(1).strip()}
            matched_meta = True
        if not matched_meta and "description" not in data:
            data["description"] = ptxt

    for h in soup.find_all(["h2", "h3", "h4"]):
        htxt = h.get_text(" ", strip=True).lower()
        nxt = h.find_next_sibling(["ul", "ol"])
        if nxt is None:
            continue
        items = [" ".join(li.get_text(" ", strip=True).split()) for li in nxt.find_all("li")]
        items = [it for it in items if it]
        if "ingredient" in htxt:
            data["recipeIngredient"] = items
        elif any(w in htxt for w in ("instruction", "direction", "method", "step")):
            data["recipeInstructions"] = [{"@type": "HowToStep", "text": it} for it in items]
        elif any(w in htxt for w in ("equipment", "tool")):
            data["tool"] = [{"@type": "HowToTool", "name": it} for it in items]

    data.setdefault("name", "Untitled Recipe")
    return data


# ---------------------------------------------------------------------------
# Unified Loader
# ---------------------------------------------------------------------------
def load_schema_recipe(
    raw: str,
    *,
    fmt: str | None = None,
    filename: str | None = None,
) -> tuple[dict[str, Any], str]:
    """Parse raw recipe markup in any schema.org format -> ``(schema_dict, detected_format)``."""
    detected = detect_recipe_format(raw, filename=filename, explicit_format=fmt)
    if detected == "json-ld":
        return parse_jsonld_recipe(raw), "json-ld"
    if detected == "microdata":
        return parse_microdata_recipe(raw), "microdata"
    if detected == "rdfa":
        return parse_rdfa_recipe(raw), "rdfa"
    if detected in _RDF_FORMAT_MAP:
        return parse_rdf_recipe(raw, rdf_format=detected), detected
    return parse_without_markup_recipe(raw), "none"


# ---------------------------------------------------------------------------
# Bidirectional Model Conversion (Schema.org <-> Saffron Internal Model)
# ---------------------------------------------------------------------------
def _normalize_image_entries(raw_img: Any, fallback_alt: str = "") -> list[dict[str, str]]:
    """Return order-preserving, URL-deduplicated ``[{"url": ..., "alt": ...}]`` image entries."""
    out: list[dict[str, str]] = []
    seen: set[str] = set()

    def _visit(item: Any) -> None:
        if not item:
            return
        if isinstance(item, list):
            for sub in item:
                _visit(sub)
            return
        if isinstance(item, dict):
            raw_url = item.get("url") or item.get("contentUrl") or item.get("@id") or ""
            if isinstance(raw_url, list):
                urls = [str(u).strip() for u in raw_url if str(u or "").strip()]
            else:
                u_str = str(raw_url or "").strip()
                urls = [u_str] if u_str else []
            alt = str(item.get("caption") or item.get("description") or item.get("name") or fallback_alt).strip()
            for u in urls:
                if u not in seen:
                    seen.add(u)
                    out.append({"url": u, "alt": alt})
            return
        u_str = str(item).strip()
        if u_str and u_str not in seen:
            seen.add(u_str)
            out.append({"url": u_str, "alt": str(fallback_alt or "").strip()})

    _visit(raw_img)
    return out


def _extract_all_images(raw_img: Any, fallback_alt: str = "") -> tuple[str, str, list[dict[str, str]]]:
    entries = _normalize_image_entries(raw_img, fallback_alt=fallback_alt)
    if not entries:
        return "", str(fallback_alt or "").strip(), []
    hero = entries[0]
    return hero["url"], hero["alt"] or str(fallback_alt or "").strip(), entries[1:]


def _extract_image_and_alt(raw_img: Any, fallback_alt: str = "") -> tuple[str, str]:
    hero_url, hero_alt, _extras = _extract_all_images(raw_img, fallback_alt=fallback_alt)
    return hero_url, hero_alt


def _extract_author(raw_author: Any, default_author: str = "") -> str:
    if not raw_author:
        return default_author
    item = raw_author[0] if isinstance(raw_author, list) and raw_author else raw_author
    if isinstance(item, dict):
        return str(item.get("name") or default_author).strip()
    return str(item).strip() or default_author


def _extract_yield(raw_yield: Any) -> str:
    if raw_yield is None:
        return "4 servings"
    if isinstance(raw_yield, list):
        for candidate in raw_yield:
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
        return str(raw_yield[0]).strip() if raw_yield else "4 servings"
    return str(raw_yield).strip() or "4 servings"


def _extract_additional_props(schema_dict: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for item in _as_list(schema_dict.get("additionalProperty")):
        if isinstance(item, dict) and item.get("name"):
            out[str(item["name"]).strip()] = item.get("value")
    return out


def _extract_ingredients_with_groups(schema_dict: dict[str, Any], props: dict[str, Any]) -> list[dict[str, Any]]:
    raw_ings = [str(x).strip() for x in _as_list(schema_dict.get("recipeIngredient")) if str(x).strip()]
    group_spec = props.get("ingredientGroups")
    if isinstance(group_spec, str):
        try:
            group_spec = json.loads(group_spec)
        except Exception:
            group_spec = None

    lines_with_groups: list[str] = []
    if isinstance(group_spec, list) and group_spec:
        # Format A: [{"name": "Dough", "count": 4}, ...]
        if all(isinstance(g, dict) and "count" in g for g in group_spec):
            cursor = 0
            for grp in group_spec:
                gname = str(grp.get("name") or "").strip()
                cnt = max(0, int(grp.get("count") or 0))
                if gname:
                    lines_with_groups.append(f"[{gname}]")
                for ing_line in raw_ings[cursor : cursor + cnt]:
                    lines_with_groups.append(ing_line)
                cursor += cnt
            for leftover in raw_ings[cursor:]:
                lines_with_groups.append(leftover)
        # Format B: [{"name": "Dough", "ingredients": [...]}, ...]
        elif all(isinstance(g, dict) and isinstance(g.get("ingredients"), list) for g in group_spec):
            for grp in group_spec:
                gname = str(grp.get("name") or "").strip()
                if gname:
                    lines_with_groups.append(f"[{gname}]")
                for ing_line in grp.get("ingredients") or []:
                    if str(ing_line).strip():
                        lines_with_groups.append(str(ing_line).strip())
        else:
            lines_with_groups = raw_ings
    elif isinstance(group_spec, dict):
        for gname, glist in group_spec.items():
            if gname:
                lines_with_groups.append(f"[{str(gname).strip()}]")
            for ing_line in _as_list(glist):
                if str(ing_line).strip():
                    lines_with_groups.append(str(ing_line).strip())
    else:
        lines_with_groups = raw_ings

    parsed = parse_ingredients_lines(lines_with_groups)
    return [p.to_dict() for p in parsed]


def _extract_steps_images_and_notes(
    schema_dict: dict[str, Any],
) -> tuple[list[str], list[list[dict[str, str]]], list[dict[str, str]]]:
    steps: list[str] = []
    step_images: list[list[dict[str, str]]] = []
    notes: list[dict[str, str]] = []

    def visit(item: Any) -> None:
        if item is None:
            return
        if isinstance(item, str):
            for part in re.split(r"\n+", item.strip()):
                cleaned = part.strip()
                if cleaned:
                    steps.append(cleaned)
                    step_images.append([])
            return
        if isinstance(item, list):
            for sub in item:
                visit(sub)
            return
        if isinstance(item, dict):
            itype = _strip_schema_prefix(str(item.get("@type") or "HowToStep"))
            if itype == "HowToTip":
                text = str(item.get("text") or item.get("description") or "").strip()
                if text:
                    note_type = _strip_schema_prefix(str(item.get("additionalType") or "tip")).lower()
                    if note_type not in _DEFAULT_NOTE_TITLES:
                        note_type = "tip"
                    title = str(item.get("name") or _DEFAULT_NOTE_TITLES.get(note_type, "Kitchen Note")).strip()
                    notes.append({"note_type": note_type, "title": title, "text": text})
                return
            if itype in ("HowToSection", "ItemList"):
                for sub in _as_list(item.get("itemListElement")):
                    visit(sub)
                return
            text = str(item.get("text") or item.get("name") or "").strip()
            if text:
                steps.append(text)
                step_images.append(_normalize_image_entries(item.get("image"), fallback_alt=""))

    visit(schema_dict.get("recipeInstructions"))
    return steps, step_images, notes


def _extract_steps_and_notes(schema_dict: dict[str, Any]) -> tuple[list[str], list[dict[str, str]]]:
    steps, _step_images, notes = _extract_steps_images_and_notes(schema_dict)
    return steps, notes


def _extract_nutrition_rows(nutr_obj: Any) -> tuple[list[tuple[str, str]], str]:
    if not isinstance(nutr_obj, dict):
        return [], ""
    rows: list[tuple[str, str]] = []
    serving_size = str(nutr_obj.get("servingSize") or "").strip()
    seen: set[str] = set()
    for sk, label in NUTRITION_SCHEMA_TO_LABEL.items():
        raw_val = nutr_obj.get(sk)
        if raw_val is None or str(raw_val).strip() == "":
            continue
        val_str = str(raw_val).strip()
        if sk == "calories":
            val_str = _normalize_kcal_string(val_str)
        rows.append((label, val_str))
        seen.add(sk)
    for k, v in nutr_obj.items():
        if k in seen or k.startswith("@") or k == "servingSize" or v is None:
            continue
        if isinstance(v, (str, int, float)) and str(v).strip():
            rows.append((k, str(v).strip()))
    return rows, serving_size


def _extract_nutrition_block(schema_dict: dict[str, Any]) -> dict[str, Any] | None:
    nutr_obj = schema_dict.get("nutrition")
    rows, serving_size = _extract_nutrition_rows(nutr_obj)
    components: list[dict[str, Any]] = []
    for part in _as_list(schema_dict.get("hasPart")):
        if not isinstance(part, dict):
            continue
        c_rows, c_serving = _extract_nutrition_rows(part.get("nutrition"))
        if not c_rows:
            continue
        c_weight_raw = str(part.get("recipeYield") or c_serving or "").strip()
        c_basis = "per_100g" if re.search(r"\b100\s*g\b", c_serving, re.IGNORECASE) else "total"
        components.append(
            {
                "name": str(part.get("name") or "Component").strip(),
                "weight_raw": c_weight_raw,
                "weight_g": parse_weight_grams(c_weight_raw),
                "basis": c_basis,
                "rows": c_rows,
            }
        )

    if not rows and not components:
        return None

    serving_weight_raw = ""
    per_label = "mixed batch" if components else "per serving"
    if serving_size:
        m_parens = re.match(r"^(.+?)\s*\(([^)]*\bg\b[^)]*)\)\s*$", serving_size, re.IGNORECASE)
        if m_parens:
            per_label = m_parens.group(1).strip()
            serving_weight_raw = m_parens.group(2).strip()
        elif parse_weight_grams(serving_size) is not None and not re.search(r"\b(?:slice|bun|portion|serving)\b", serving_size, re.IGNORECASE):
            serving_weight_raw = serving_size
        else:
            per_label = serving_size

    title = "Mixed Dish Nutrition" if components else "Nutrition"
    return {
        "title": title,
        "per": per_label,
        "rows": rows,
        "components": components,
        "serving_weight_raw": serving_weight_raw,
        "total_weight_raw": "",
    }


def schema_to_saffron_model(
    schema_dict: dict[str, Any],
    *,
    overrides: dict[str, Any] | None = None,
    default_author: str = "",
) -> dict[str, Any]:
    """Convert a canonical ``https://schema.org/Recipe`` dict into Saffron's recipe model."""
    ov = overrides or {}
    props = _extract_additional_props(schema_dict)

    title = str(ov.get("title") or schema_dict.get("name") or "Untitled Recipe").strip()
    raw_id = ov.get("id") or schema_dict.get("identifier") or ""
    if not raw_id and isinstance(schema_dict.get("@id"), str) and "#" in schema_dict["@id"]:
        raw_id = schema_dict["@id"].rsplit("#", 1)[-1]
    recipe_id = str(raw_id or _slugify(title)).strip()

    subtitle = str(ov.get("subtitle") or props.get("subtitle") or "").strip()
    summary = str(ov.get("summary") or schema_dict.get("description") or "").strip()
    servings_raw = str(ov.get("servings") or ov.get("yield") or _extract_yield(schema_dict.get("recipeYield"))).strip()
    base_servings, yield_unit = parse_servings(servings_raw)

    prep_src = ov.get("prep") if ov.get("prep") is not None else schema_dict.get("prepTime")
    cook_src = ov.get("cook") if ov.get("cook") is not None else schema_dict.get("cookTime")
    rest_src = ov.get("rest") if ov.get("rest") is not None else props.get("restTime")
    total_src = ov.get("total") if ov.get("total") is not None else schema_dict.get("totalTime")

    prep_min = parse_duration_minutes(prep_src) if prep_src else None
    cook_min = parse_duration_minutes(cook_src) if cook_src else None
    rest_min = parse_duration_minutes(rest_src) if rest_src else None
    total_min = parse_duration_minutes(total_src) if total_src else None

    prep_raw = format_human_duration(prep_min) if prep_min is not None else str(prep_src or "").strip()
    cook_raw = format_human_duration(cook_min) if cook_min is not None else str(cook_src or "").strip()
    rest_raw = format_human_duration(rest_min) if rest_min is not None else str(rest_src or "").strip()
    if total_min is None:
        parts = [m for m in (prep_min, cook_min, rest_min) if m is not None]
        if parts:
            total_min = sum(parts)
    total_raw = format_human_duration(total_min) if total_min is not None else str(total_src or "").strip()

    courses = normalize_recipe_categories(ov.get("course") or ov.get("category") or schema_dict.get("recipeCategory"))
    course = courses[0] if courses else ""
    course_keys = [c.lower() for c in courses]
    course_key = course_keys[0] if course_keys else ""
    cat_keys = category_match_keys(courses)
    cuisine_raw = ov.get("cuisine") or schema_dict.get("recipeCuisine") or ""
    cuisine = str(cuisine_raw[0] if isinstance(cuisine_raw, list) and cuisine_raw else cuisine_raw).strip()

    if ov.get("diet"):
        diets = [d.strip() for d in str(ov["diet"]).split(",") if d.strip()]
    else:
        diets = [_extract_diet_label(d) for d in _as_list(schema_dict.get("suitableForDiet")) if str(d).strip()]

    if ov.get("tags"):
        tags = [t.strip() for t in str(ov["tags"]).split(",") if t.strip()]
    else:
        kw = schema_dict.get("keywords")
        if isinstance(kw, list):
            tags = [str(t).strip() for t in kw if str(t).strip()]
        elif isinstance(kw, str):
            tags = [t.strip() for t in kw.split(",") if t.strip()]
        else:
            tags = []

    difficulty = str(ov.get("difficulty") or props.get("difficulty") or "").strip()
    season = str(ov.get("season") or props.get("season") or "").strip()
    temp_raw = ov.get("temp") or ov.get("oven") or props.get("ovenTemperature") or ""
    temp_info = parse_temperature(str(temp_raw)) if temp_raw else None

    img_url, img_alt, extra_images = _extract_all_images(schema_dict.get("image"), fallback_alt=title)
    image = str(ov.get("image") or img_url).strip()
    image_alt = str(ov.get("image-alt") or img_alt or title).strip()

    author = str(ov.get("author") or _extract_author(schema_dict.get("author"), default_author)).strip()
    source = str(ov.get("source") or props.get("source") or schema_dict.get("isBasedOn") or "").strip()
    date_str = str(ov.get("date") or schema_dict.get("datePublished") or "").strip()
    rating_val = _parse_rating_value(ov.get("rating") if ov.get("rating") else schema_dict.get("aggregateRating"))

    ingredients = _extract_ingredients_with_groups(schema_dict, props)
    steps, step_images, notes = _extract_steps_images_and_notes(schema_dict)
    equipment = []
    for tool in _as_list(schema_dict.get("tool")):
        if isinstance(tool, dict):
            nm = str(tool.get("name") or "").strip()
            if nm:
                equipment.append(nm)
        elif str(tool).strip():
            equipment.append(str(tool).strip())
    nutrition = _extract_nutrition_block(schema_dict)

    in_language = str(ov.get("inLanguage") or schema_dict.get("inLanguage") or "").strip()
    raw_alt = schema_dict.get("alternateName")
    alt_names: list[str] = []
    localized_names: dict[str, str] = {}
    if isinstance(raw_alt, dict):
        for lk, lv in raw_alt.items():
            s = str(lv or "").strip()
            if s:
                localized_names[str(lk).strip().lower()] = s
                if s not in alt_names:
                    alt_names.append(s)
    elif isinstance(raw_alt, list):
        for item in raw_alt:
            if isinstance(item, dict) and item.get("@value"):
                s = str(item["@value"]).strip()
                lk = str(item.get("@language") or "").strip().lower()
                if lk and s:
                    localized_names[lk] = s
                if s and s not in alt_names:
                    alt_names.append(s)
            else:
                s = str(item or "").strip()
                if s and s not in alt_names:
                    alt_names.append(s)
    elif isinstance(raw_alt, str) and raw_alt.strip():
        alt_names.append(raw_alt.strip())

    raw_trans_prop = props.get("translations")
    embedded_translations: dict[str, dict[str, Any]] = {}
    if isinstance(raw_trans_prop, str) and raw_trans_prop.strip().startswith("{"):
        try:
            parsed_tr = json.loads(raw_trans_prop)
            if isinstance(parsed_tr, dict):
                embedded_translations = {
                    str(k).strip().lower(): v for k, v in parsed_tr.items() if isinstance(v, dict)
                }
        except Exception:
            pass
    elif isinstance(raw_trans_prop, dict):
        embedded_translations = {
            str(k).strip().lower(): v for k, v in raw_trans_prop.items() if isinstance(v, dict)
        }
    elif isinstance(schema_dict.get("translations"), dict):
        embedded_translations = {
            str(k).strip().lower(): v for k, v in schema_dict["translations"].items() if isinstance(v, dict)
        }
    for lk, tr in embedded_translations.items():
        ln = str(tr.get("localizedName") or tr.get("name") or "").strip()
        if ln:
            localized_names.setdefault(lk, ln)
            if ln not in alt_names:
                alt_names.append(ln)

    return {
        "id": recipe_id,
        "title": title,
        "in_language": in_language,
        "alternate_names": alt_names,
        "localized_names": localized_names,
        "translations": embedded_translations,
        "subtitle": subtitle,
        "summary": summary,
        "servings_raw": servings_raw,
        "base_servings": base_servings,
        "yield_unit": yield_unit,
        "prep_raw": prep_raw,
        "prep_min": prep_min,
        "cook_raw": cook_raw,
        "cook_min": cook_min,
        "rest_raw": rest_raw,
        "rest_min": rest_min,
        "total_raw": total_raw,
        "total_min": total_min,
        "difficulty": difficulty,
        "course": course,
        "courses": courses,
        "course_key": course_key,
        "course_keys": course_keys,
        "category_keys": cat_keys,
        "cuisine": cuisine,
        "diets": diets,
        "tags": tags,
        "season": season,
        "temp": temp_info,
        "image": image,
        "image_alt": image_alt,
        "extra_images": extra_images,
        "author": author,
        "source": source,
        "date": date_str,
        "rating": rating_val,
        "ingredients": ingredients,
        "steps": steps,
        "step_images": step_images,
        "equipment": equipment,
        "nutrition": nutrition,
        "notes": notes,
        "nutrition_mode": str(ov.get("nutrition") or props.get("nutritionMode") or "").strip().lower(),
        "cooked_weight": str(props.get("cookedWeight") or "").strip(),
        "schema_jsonld": dict(schema_dict),
    }


def _nutrition_rows_to_schema_dict(rows: list[tuple[str, str]], *, serving_size: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {"@type": "NutritionInformation"}
    if serving_size:
        out["servingSize"] = serving_size
    for k, v in rows:
        key_clean = str(k or "").strip()
        val_clean = str(v or "").strip()
        if not key_clean or not val_clean:
            continue
        sk = NUTRITION_LABEL_TO_SCHEMA.get(key_clean.lower())
        if sk == "calories":
            out[sk] = _to_schema_calories(val_clean)
        elif sk:
            out[sk] = val_clean
        else:
            out[key_clean] = val_clean
    return out


def _make_schema_image_object(url: str, alt: str = "", title: str = "") -> dict[str, Any]:
    obj: dict[str, Any] = {"@type": "ImageObject", "url": url}
    clean_alt = str(alt or "").strip()
    if clean_alt and clean_alt != title:
        obj["caption"] = clean_alt
    return obj


def saffron_to_schema_jsonld(
    record: dict[str, Any],
    *,
    base_schema: dict[str, Any] | None = None,
    image_url: str | None = None,
    extra_image_urls: list[dict[str, str]] | None = None,
    step_image_urls: list[list[dict[str, str]]] | None = None,
) -> dict[str, Any]:
    """Emit a clean, spec-compliant ``https://schema.org/Recipe`` JSON-LD dict."""
    ld: dict[str, Any] = dict(base_schema) if isinstance(base_schema, dict) else {}
    ld["@context"] = SCHEMA_CONTEXT
    ld["@type"] = "Recipe"
    if record.get("id"):
        ld["identifier"] = str(record["id"])
    ld["name"] = str(record.get("title") or ld.get("name") or "")
    if record.get("in_language"):
        ld["inLanguage"] = str(record["in_language"])
    alt_list: list[str] = []
    for cand in list(_as_list(ld.get("alternateName"))) + list(record.get("alternate_names") or []):
        s = str(cand or "").strip() if not isinstance(cand, dict) else str(cand.get("@value") or "").strip()
        if s and s != ld["name"] and s not in alt_list:
            alt_list.append(s)
    if alt_list:
        ld["alternateName"] = alt_list

    if record.get("summary"):
        ld["description"] = str(record["summary"])
    if record.get("author"):
        ld["author"] = {"@type": "Person", "name": str(record["author"])}
    if record.get("date"):
        ld["datePublished"] = str(record["date"])
    cats = normalize_recipe_categories(record.get("courses") or record.get("course"))
    if len(cats) == 1:
        ld["recipeCategory"] = cats[0]
    elif len(cats) > 1:
        ld["recipeCategory"] = cats
    if record.get("cuisine"):
        ld["recipeCuisine"] = str(record["cuisine"])
    if record.get("diets"):
        ld["suitableForDiet"] = [_diet_to_schema_uri(d) for d in record["diets"]]
    if record.get("tags"):
        ld["keywords"] = ", ".join(str(t) for t in record["tags"])
    if record.get("servings_raw"):
        ld["recipeYield"] = str(record["servings_raw"])

    iso_prep = record.get("iso_prep") or format_iso_duration(record.get("prep_min"))
    iso_cook = record.get("iso_cook") or format_iso_duration(record.get("cook_min"))
    iso_total = record.get("iso_total") or format_iso_duration(record.get("total_min"))
    if iso_prep:
        ld["prepTime"] = iso_prep
    if iso_cook:
        ld["cookTime"] = iso_cook
    if iso_total:
        ld["totalTime"] = iso_total

    title_str = str(record.get("title") or "")
    eff_extra_imgs = extra_image_urls if extra_image_urls is not None else list(record.get("extra_images") or [])
    if image_url:
        alt = str(record.get("image_alt") or title_str)
        if eff_extra_imgs:
            img_list = [_make_schema_image_object(image_url, alt, title_str)]
            for ex in eff_extra_imgs:
                ex_url = str((ex or {}).get("url") or "").strip()
                if ex_url:
                    img_list.append(_make_schema_image_object(ex_url, str(ex.get("alt") or ""), title_str))
            ld["image"] = img_list
        else:
            ld["image"] = (
                {"@type": "ImageObject", "url": image_url, "caption": alt}
                if alt and alt != title_str
                else image_url
            )

    ings = list(record.get("ingredients") or [])
    if ings:
        ing_lines: list[str] = []
        groups_ordered: list[dict[str, Any]] = []
        for ing in ings:
            amt = str(ing.get("amount_raw") or "").strip()
            nm = str(ing.get("name") or "").strip()
            note = str(ing.get("note") or "").strip()
            text = f"{amt} {nm}".strip()
            if note:
                text = f"{text}, {note}"
            ing_lines.append(text)
            grp = str(ing.get("group") or "").strip()
            if grp:
                if groups_ordered and groups_ordered[-1]["name"] == grp:
                    groups_ordered[-1]["count"] += 1
                else:
                    groups_ordered.append({"name": grp, "count": 1})
        ld["recipeIngredient"] = ing_lines
    else:
        groups_ordered = []

    eff_step_imgs: list[list[dict[str, str]]]
    if step_image_urls is not None:
        eff_step_imgs = step_image_urls
    elif record.get("step_images") is not None:
        eff_step_imgs = list(record.get("step_images") or [])
    elif isinstance(base_schema, dict) and base_schema.get("recipeInstructions"):
        _bs, eff_step_imgs, _bn = _extract_steps_images_and_notes(base_schema)
    else:
        eff_step_imgs = []

    instructions: list[dict[str, Any]] = []
    for idx, step in enumerate(record.get("steps_plain") or record.get("steps") or []):
        s_txt = str(step).strip()
        if s_txt:
            step_obj: dict[str, Any] = {"@type": "HowToStep", "text": s_txt}
            if idx < len(eff_step_imgs) and eff_step_imgs[idx]:
                s_objs = [
                    _make_schema_image_object(str(si.get("url") or "").strip(), str(si.get("alt") or ""), title_str)
                    for si in eff_step_imgs[idx]
                    if str((si or {}).get("url") or "").strip()
                ]
                if len(s_objs) == 1:
                    step_obj["image"] = s_objs[0]
                elif len(s_objs) > 1:
                    step_obj["image"] = s_objs
            instructions.append(step_obj)
    for note in record.get("notes") or []:
        if isinstance(note, dict) and note.get("text"):
            tip: dict[str, Any] = {
                "@type": "HowToTip",
                "text": str(note["text"]).strip(),
            }
            if note.get("title"):
                tip["name"] = str(note["title"]).strip()
            if note.get("note_type"):
                tip["additionalType"] = str(note["note_type"]).strip()
            instructions.append(tip)
    if instructions:
        ld["recipeInstructions"] = instructions

    equipment = list(record.get("equipment") or [])
    if equipment:
        ld["tool"] = [{"@type": "HowToTool", "name": str(t)} for t in equipment]

    # NutritionInformation & optional mixed-dish hasPart components
    nutr_profile = record.get("nutrition_profile") or {}
    nutr_rows = [
        (str(it.get("label") or ""), str(it.get("value") or ""))
        for it in (record.get("nutrition") or [])
        if isinstance(it, dict) and it.get("label") and it.get("value")
    ]
    comps = list(nutr_profile.get("components") or [])
    if comps:
        ld["hasPart"] = [
            {
                "@type": "Recipe",
                "name": str(comp.get("name") or "Component"),
                "recipeYield": str(comp.get("weight_raw") or (f"{comp['weight_g']:g} g" if comp.get("weight_g") else "")),
                "nutrition": _nutrition_rows_to_schema_dict(
                    list(comp.get("rows") or []),
                    serving_size="100 g" if comp.get("basis") == "per_100g" else "",
                ),
            }
            for comp in comps
        ]
        # Store computed per-serving or per-100g summary in top-level nutrition
        per_serv = list(nutr_profile.get("nutrients_per_serving") or [])
        if per_serv:
            serv_rows = [(str(it["label"]), str(it["formatted"])) for it in per_serv]
            serv_g = nutr_profile.get("serving_weight_g")
            serv_sz = f"per portion ({round(float(serv_g))} g)" if serv_g else str(nutr_profile.get("per") or "")
            ld["nutrition"] = _nutrition_rows_to_schema_dict(serv_rows, serving_size=serv_sz)
    elif nutr_rows:
        serv_g = nutr_profile.get("serving_weight_g")
        per_lbl = str(nutr_profile.get("per") or "per serving")
        if serv_g:
            serv_sz = f"{per_lbl} ({round(float(serv_g))} g)" if "g)" not in per_lbl else per_lbl
        else:
            serv_sz = per_lbl
        ld["nutrition"] = _nutrition_rows_to_schema_dict(nutr_rows, serving_size=serv_sz)

    if record.get("rating") is not None:
        ld["aggregateRating"] = {
            "@type": "AggregateRating",
            "ratingValue": record["rating"],
            "ratingCount": 1,
        }

    # Merge Saffron editorial extensions cleanly as schema.org PropertyValue entries
    prop_map: dict[str, Any] = {}
    for existing in _as_list(ld.get("additionalProperty")):
        if isinstance(existing, dict) and existing.get("name"):
            prop_map[str(existing["name"])] = existing.get("value")
    if record.get("subtitle"):
        prop_map["subtitle"] = str(record["subtitle"])
    if record.get("rest_min") is not None:
        iso_rest = format_iso_duration(record["rest_min"])
        if iso_rest:
            prop_map["restTime"] = iso_rest
    if record.get("difficulty"):
        prop_map["difficulty"] = str(record["difficulty"])
    if record.get("season"):
        prop_map["season"] = str(record["season"])
    if record.get("temp") and isinstance(record["temp"], dict):
        prop_map["ovenTemperature"] = f"{record['temp']['c']} °C"
    if record.get("source"):
        prop_map["source"] = str(record["source"])
    if nutr_profile.get("is_auto_calculated") and nutr_profile.get("nutrition_source"):
        prop_map["nutritionSource"] = str(nutr_profile["nutrition_source"])
    if groups_ordered and "ingredientGroups" not in prop_map:
        prop_map["ingredientGroups"] = groups_ordered
    if isinstance(record.get("translations"), dict) and record["translations"]:
        prop_map["translations"] = record["translations"]
    if prop_map:
        ld["additionalProperty"] = [
            {
                "@type": "PropertyValue",
                "name": k,
                "value": json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict)) else v,
            }
            for k, v in prop_map.items()
        ]

    return ld


def serialize_schema_rdf(schema_dict: dict[str, Any], rdf_format: str = "turtle") -> str:
    """Serialize a ``schema.org/Recipe`` JSON-LD dict to Turtle, RDF/XML, N-Triples, etc. offline."""
    expanded = dict(schema_dict)
    # Use inline @vocab context so rdflib never performs network calls to schema.org
    expanded["@context"] = {
        "@vocab": "https://schema.org/",
        "suitableForDiet": {"@type": "@id"},
    }
    g = Graph()
    g.bind("schema", _SCHEMA_HTTPS_NS)
    g.parse(data=json.dumps(expanded, ensure_ascii=False), format="json-ld")
    target = _RDF_FORMAT_MAP.get(rdf_format, rdf_format)
    return g.serialize(format=target)
