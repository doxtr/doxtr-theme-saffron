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
    sub.lower(): sub
    for _slug, _label, subs in CANONICAL_CATEGORY_TREE
    for sub in subs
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
