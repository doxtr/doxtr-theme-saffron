"""Shared EU-aligned allergen detection and disliked-food exclusion matching.

Used across Saffron HTML/finder rendering, catalog API export, and OpenRecipe Kitchen
so allergen and ingredient-dislike filtering behave identically everywhere.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

from .i18n import expand_query_term, fold_text

ALLERGEN_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "key": "nuts",
        "label": "Tree Nuts",
        "keywords": (
            "almond", "almonds", "mandel", "mandeln",
            "walnut", "walnuts", "walnuss", "walnuesse",
            "hazelnut", "hazelnuts", "haselnuss", "haselnuesse",
            "cashew", "cashews",
            "pistachio", "pistachios", "pistazie", "pistazien",
            "pecan", "pecans", "pekannuss",
            "macadamia", "brazil nut", "brazil nuts", "paranuss",
            "pine nut", "pine nuts", "pinienkern", "pinienkerne",
            "chestnut", "chestnuts", "maroni", "kastanie",
            "praline", "marzipan", "frangipane", "gianduja",
            "nutella", "amaretti", "nougat",
            "amande", "amandes", "noix", "noisette", "noisettes", "pistache", "chataigne",
            "mandorla", "mandorle", "noce", "noci", "nocciola", "nocciole", "pistacchio", "pinoli", "castagna",
            "almendra", "almendras", "nuez", "nueces", "avellana", "avellanas", "pistacho", "castana",
            "lewz", "ġewż", "gewz", "gellewz", "ġellewż", "pistacci",
        ),
        "exclusions": (
            "butternut", "nutmeg", "muskatnuss", "doughnut", "donut",
            "coconut", "kokosnuss", "water chestnut",
            "peanut", "peanuts", "erdnuss", "erdnuesse",
        ),
    },
    {
        "key": "peanuts",
        "label": "Peanuts",
        "keywords": (
            "peanut", "peanuts", "peanut butter", "peanut oil",
            "erdnuss", "erdnuesse", "erdnussbutter", "erdnussoel",
            "groundnut", "groundnuts", "arachis",
            "cacahuete", "cacahuetes", "arachide", "arachidi", "cacahuete", "karawett",
        ),
        "exclusions": (),
    },
    {
        "key": "dairy",
        "label": "Dairy",
        "keywords": (
            "milk", "milch", "buttermilk", "buttermilch", "whey", "molke",
            "butter", "ghee", "butterschmalz",
            "cream", "sahne", "rahm", "creme fraiche", "crème fraîche",
            "schmand", "sauerrahm", "mascarpone", "ricotta", "quark",
            "yogurt", "yoghurt", "joghurt", "kefir", "skyr",
            "cheese", "kaese", "parmesan", "parmigiano", "pecorino",
            "mozzarella", "burrata", "cheddar", "feta", "gruyere",
            "brie", "camembert", "gouda", "emmental", "halloumi",
            "paneer", "gorgonzola", "comte", "manchego", "cream cheese",
            "frischkaese", "condensed milk", "evaporated milk", "lactose",
            "lait", "beurre", "fromage", "yaourt", "yogourt",
            "latte", "burro", "panna", "formaggio", "parmigiano", "yogurt",
            "leche", "mantequilla", "nata", "queso", "yogur",
            "halib", "ħalib", "butir", "gobon", "ġobon", "krema",
        ),
        "exclusions": (
            "coconut milk", "kokosmilch", "coconut cream", "kokoscreme",
            "oat milk", "hafermilch", "almond milk", "mandelmilch",
            "soy milk", "sojamilch", "soya milk", "rice milk", "reismilch",
            "cashew milk", "hazelnut milk", "hemp milk", "pea milk",
            "peanut butter", "erdnussbutter", "almond butter", "mandelmus",
            "cashew butter", "tahini", "cocoa butter", "kakaobutter",
            "shea butter", "butternut", "dairy-free", "plant butter",
            "vegan butter", "vegan cheese", "vegan cream",
        ),
    },
    {
        "key": "gluten",
        "label": "Gluten / Wheat",
        "keywords": (
            "wheat", "weizen", "spelt", "dinkel", "rye", "roggen",
            "barley", "gerste", "kamut", "farro", "freekeh", "bulgur",
            "couscous", "semolina", "griess", "seitan", "malt", "malz",
            "bread", "brot", "baguette", "ciabatta", "brioche",
            "sourdough", "sauerteig", "breadcrumb", "breadcrumbs",
            "panko", "paniermehl", "semmelbroesel", "crouton", "croutons",
            "pasta", "spaghetti", "penne", "fusilli", "tagliatelle",
            "fettuccine", "linguine", "rigatoni", "lasagna", "lasagne",
            "macaroni", "orzo", "noodle", "noodles", "nudeln", "udon",
            "ramen", "gnocchi", "tortilla", "pita", "puff pastry",
            "blaetterteig", "filo", "phyllo", "flour", "mehl",
            "all-purpose flour", "bread flour", "pastry flour", "cake flour",
            "soy sauce", "sojasauce",
            "ble", "blé", "farine", "seigle", "epeautre", "orge", "pain", "pates", "pâtes", "semoule", "levain",
            "grano", "frumento", "farina", "segale", "orzo", "pane", "semola",
            "trigo", "harina", "centeno", "cebada", "pan", "pasta", "semola",
            "qamh", "qamħ", "dqiq", "hobz", "ħobż", "ghagin", "għaġin", "smid", "glutina",
        ),
        "exclusions": (
            "gluten-free", "gluten free", "glutenfrei",
            "tamari", "coconut aminos",
            "almond flour", "mandelmehl", "buckwheat flour", "buchweizenmehl",
            "buckwheat", "buchweizen", "rice flour", "reismehl",
            "corn flour", "cornmeal", "cornstarch", "maisstaerke", "maismehl",
            "chickpea flour", "kichererbsenmehl", "besan",
            "coconut flour", "kokosmehl", "oat flour", "hafermehl",
            "tapioca flour", "tapiokamehl", "potato flour", "kartoffelmehl",
            "potato starch", "kartoffelstaerke", "cassava flour",
            "rice noodle", "rice noodles", "reisnudeln", "soba 100%",
        ),
    },
    {
        "key": "eggs",
        "label": "Eggs",
        "keywords": (
            "egg", "eggs", "ei", "eier", "eigelb", "eiweiss",
            "egg yolk", "egg yolks", "egg white", "egg whites",
            "mayonnaise", "mayo", "aioli", "meringue", "baiser",
            "oeuf", "œuf", "oeufs", "œufs", "uovo", "uova", "huevo", "huevos", "bajda", "bajd",
        ),
        "exclusions": (
            "eggplant", "eggplants", "aubergine", "auberginen",
            "egg-free", "egg free", "vegan mayo",
        ),
    },
    {
        "key": "soy",
        "label": "Soy",
        "keywords": (
            "soy", "soya", "soja", "soybean", "soybeans", "sojabohne",
            "soy sauce", "sojasauce", "tamari", "miso", "tofu",
            "tempeh", "edamame", "teriyaki", "soy milk", "sojamilch",
            "soia", "sauce soja", "salsa di soia", "salsa de soja", "sojja",
        ),
        "exclusions": ("soy-free", "soy free"),
    },
    {
        "key": "sesame",
        "label": "Sesame",
        "keywords": (
            "sesame", "sesam", "tahini", "tahina", "sesame oil",
            "sesamoel", "gomashio", "gomasio", "halva", "zaatar",
            "za'atar",
            "sesamo", "sésame", "sésamo", "guljlien", "ġulġlien",
        ),
        "exclusions": ("sesame-free", "sesame free"),
    },
    {
        "key": "fish",
        "label": "Fish",
        "keywords": (
            "salmon", "lachs", "tuna", "thunfisch", "cod", "kabeljau",
            "anchovy", "anchovies", "sardelle", "sardellen",
            "sardine", "sardines", "sardine", "mackerel", "makrele",
            "trout", "forelle", "halibut", "sea bass", "wolfsbarsch",
            "haddock", "herring", "hering", "fish sauce", "fischsauce",
            "worcestershire", "dashi", "bonito", "katsuobushi",
            "fish fillet", "fish stock", "fischfond",
            "poisson", "saumon", "thon", "cabillaud", "anchois",
            "pesce", "salmone", "tonno", "merluzzo", "acciughe",
            "pescado", "salmón", "atún", "bacalao", "anchoa",
            "hut", "ħut", "salamun", "tonn",
        ),
        "exclusions": ("fish-free", "vegan fish sauce"),
    },
    {
        "key": "shellfish",
        "label": "Shellfish",
        "keywords": (
            "shrimp", "shrimps", "prawn", "prawns", "garnele", "garnelen",
            "crab", "krabbe", "lobster", "hummer", "scallop", "scallops",
            "mussel", "mussels", "muschel", "muscheln", "clam", "clams",
            "oyster", "oysters", "auster", "squid", "calamari", "octopus",
            "langoustine", "crayfish", "shellfish", "oyster sauce",
            "crevette", "crevettes", "crabe", "homard", "moule", "huitre", "calamar",
            "gamberi", "gamberetto", "granchio", "aragosta", "cozze", "vongole", "ostriche",
            "gamba", "gambas", "langostino", "cangrejo", "mejillón", "almeja", "pulpo",
            "gamblu", "gambli", "qarnit", "krustacji",
        ),
        "exclusions": ("vegan oyster sauce", "mushroom oyster sauce"),
    },
    {
        "key": "mustard",
        "label": "Mustard",
        "keywords": (
            "mustard", "senf", "dijon", "mustard seed", "mustard seeds",
            "senfkorn", "senfkoerner", "senfsaat", "mustard powder",
            "moutarde", "senape", "mostaza", "mustarda",
        ),
        "exclusions": (),
    },
    {
        "key": "celery",
        "label": "Celery",
        "keywords": (
            "celery", "sellerie", "celeriac", "knollensellerie",
            "stangensellerie", "celery salt", "celery seed",
            "celery stalk", "celery stalks", "celery ribs",
            "celeri", "céleri", "sedano", "apio", "karfus",
        ),
        "exclusions": (),
    },
)

ALLERGEN_KEYS: tuple[str, ...] = tuple(str(item["key"]) for item in ALLERGEN_CATALOG)
ALLERGEN_LABELS: dict[str, str] = {str(item["key"]): str(item["label"]) for item in ALLERGEN_CATALOG}
_ALLERGEN_MAP: dict[str, dict[str, Any]] = {str(item["key"]): item for item in ALLERGEN_CATALOG}
_WORD_BOUNDARY_CACHE: dict[str, re.Pattern[str]] = {}


def _phrase_pattern(folded_phrase: str) -> re.Pattern[str]:
    pat = _WORD_BOUNDARY_CACHE.get(folded_phrase)
    if pat is None:
        escaped = re.escape(folded_phrase)
        pat = re.compile(rf"(?<![a-z0-9]){escaped}(?![a-z0-9])")
        _WORD_BOUNDARY_CACHE[folded_phrase] = pat
    return pat


def _strip_exclusions(folded_text: str, exclusions: Iterable[str]) -> str:
    cleaned = folded_text
    for ex in sorted((fold_text(x) for x in exclusions if x), key=len, reverse=True):
        if ex and ex in cleaned:
            cleaned = _phrase_pattern(ex).sub(" ", cleaned)
    return cleaned


def _ingredient_entry_to_text(entry: Any) -> str:
    if isinstance(entry, dict):
        parts = [
            str(entry.get("name") or ""),
            str(entry.get("note") or ""),
        ]
        # Fallback if dict only carries raw text
        if not any(p.strip() for p in parts):
            parts.append(str(entry.get("raw") or entry.get("amount_raw") or ""))
        return " ".join(p for p in parts if p).strip()
    return str(entry or "").strip()


def detect_allergens(ingredients: Iterable[Any]) -> list[str]:
    """Return sorted EU-aligned allergen keys detected across *ingredients*."""
    lines = [_ingredient_entry_to_text(item) for item in (ingredients or ())]
    if not lines:
        return []
    found: set[str] = set()
    for raw_line in lines:
        folded = fold_text(raw_line)
        if not folded:
            continue
        for spec in ALLERGEN_CATALOG:
            key = str(spec["key"])
            if key in found:
                continue
            free_markers = tuple(
                fold_text(x) for x in spec["exclusions"]
                if x and ("free" in fold_text(x) or "frei" in fold_text(x))
            )
            if any(fm and _phrase_pattern(fm).search(folded) for fm in free_markers):
                continue
            sanitized = _strip_exclusions(folded, spec["exclusions"])
            for kw in spec["keywords"]:
                kw_f = fold_text(kw)
                if kw_f and _phrase_pattern(kw_f).search(sanitized):
                    found.add(key)
                    break
    return [k for k in ALLERGEN_KEYS if k in found]


def _food_term_variants(folded_term: str) -> list[str]:
    """Produce simple singular/plural variants for word-boundary exclusion matching."""
    t = folded_term.strip()
    if not t:
        return []
    variants = [t]
    if " " not in t:
        if len(t) > 4 and t.endswith("ies"):
            variants.append(t[:-3] + "y")
        if len(t) > 4 and t.endswith("es"):
            variants.append(t[:-2])
        if len(t) > 3 and t.endswith("s") and not t.endswith("ss"):
            variants.append(t[:-1])
        else:
            variants.append(t + "s")
            variants.append(t + "es")
    else:
        head, tail = t.rsplit(" ", 1)
        for v in _food_term_variants(tail):
            cand = f"{head} {v}"
            if cand not in variants:
                variants.append(cand)
    out: list[str] = []
    for v in variants:
        if v and v not in out:
            out.append(v)
    return out


def text_matches_excluded_food(haystack: str, food_term: str) -> bool:
    """Return True if *food_term* (or any cross-lingual synonym) appears as a whole word in *haystack*."""
    term_f = fold_text(food_term)
    if not term_f:
        return False
    hay_f = fold_text(haystack)
    if not hay_f:
        return False
    candidates: list[str] = []
    for base_syn in expand_query_term(term_f):
        for variant in _food_term_variants(base_syn):
            if variant and variant not in candidates:
                candidates.append(variant)
    for variant in candidates:
        if _phrase_pattern(variant).search(hay_f):
            return True
        if len(variant) >= 5 and " " not in variant and re.search(rf"(?<![a-z0-9]){re.escape(variant)}", hay_f):
            return True
    return False


def normalize_exclusions(
    raw_allergens: str | Iterable[str] | None = None,
    raw_foods: str | Iterable[str] | None = None,
) -> tuple[list[str], list[str]]:
    """Normalize allergen keys and comma-separated disliked food terms."""
    allergen_tokens: list[str] = []
    if isinstance(raw_allergens, str):
        allergen_tokens = [p.strip() for p in raw_allergens.split(",")]
    elif raw_allergens is not None:
        for item in raw_allergens:
            allergen_tokens.extend(p.strip() for p in str(item or "").split(","))

    clean_allergens: list[str] = []
    for tok in allergen_tokens:
        k = fold_text(tok)
        if k in _ALLERGEN_MAP and k not in clean_allergens:
            clean_allergens.append(k)

    food_tokens: list[str] = []
    if isinstance(raw_foods, str):
        food_tokens = [p.strip() for p in raw_foods.split(",")]
    elif raw_foods is not None:
        for item in raw_foods:
            food_tokens.extend(p.strip() for p in str(item or "").split(","))

    seen_foods: set[str] = set()
    clean_foods: list[str] = []
    for tok in food_tokens:
        norm = fold_text(tok)
        if norm and norm not in seen_foods:
            seen_foods.add(norm)
            clean_foods.append(tok.strip())

    return clean_allergens, clean_foods


def recipe_matches_exclusions(
    recipe_allergens: Iterable[str],
    ingredient_texts: Iterable[Any],
    *,
    title: str = "",
    tags: Iterable[str] = (),
    exclude_allergens: Iterable[str] = (),
    exclude_foods: Iterable[str] = (),
) -> bool:
    """Return True when a recipe should be EXCLUDED by active allergens or food dislikes."""
    ex_allergens, ex_foods = normalize_exclusions(exclude_allergens, exclude_foods)
    if not ex_allergens and not ex_foods:
        return False

    if ex_allergens:
        rec_set = {fold_text(a) for a in (recipe_allergens or ()) if a}
        if any(a in rec_set for a in ex_allergens):
            return True

    if ex_foods:
        parts = [str(title or "")]
        parts.extend(str(t or "") for t in (tags or ()))
        parts.extend(_ingredient_entry_to_text(i) for i in (ingredient_texts or ()))
        hay = " | ".join(p for p in parts if p)
        for term in ex_foods:
            if text_matches_excluded_food(hay, term):
                return True

    return False
