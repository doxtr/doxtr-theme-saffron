"""Shared 6-language localization, extended diacritic folding, and culinary thesaurus for Saffron.

Zero Sphinx dependencies so standalone scripts, OpenRecipe.eu validators, and OpenRecipe Kitchen
can all share the exact same UI catalogs, folding rules, concept expansion, and sidecar overlay logic.
"""

from __future__ import annotations

import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

DATA_DIR = Path(__file__).resolve().parent / "data"
I18N_DIR = DATA_DIR / "i18n"
THESAURUS_PATH = DATA_DIR / "culinary_thesaurus.json"

SUPPORTED_LANGUAGES: tuple[str, ...] = ("en", "de", "fr", "it", "es", "mt")
DEFAULT_LANGUAGE: str = "en"

LANGUAGE_META: dict[str, dict[str, str]] = {
    "en": {"code": "en", "name": "English", "native": "English", "short": "EN"},
    "de": {"code": "de", "name": "German", "native": "Deutsch", "short": "DE"},
    "fr": {"code": "fr", "name": "French", "native": "Français", "short": "FR"},
    "it": {"code": "it", "name": "Italian", "native": "Italiano", "short": "IT"},
    "es": {"code": "es", "name": "Spanish", "native": "Español", "short": "ES"},
    "mt": {"code": "mt", "name": "Maltese", "native": "Malti", "short": "MT"},
}

# Extended transliteration map covering Maltese ħ/Ħ, Turkish ı, German ß/ä/ö/ü,
# Nordic ø/æ/ð/þ, French œ, Polish ł, Croatian đ, etc.
_STRIP_MAP = str.maketrans(
    {
        "ß": "ss",
        "ħ": "h",
        "ı": "i",
        "ł": "l",
        "đ": "d",
        "ð": "d",
        "þ": "th",
        "ø": "o",
        "æ": "ae",
        "œ": "oe",
    }
)
_FOLD_MAP = str.maketrans(
    {
        "ä": "ae",
        "ö": "oe",
        "ü": "ue",
        "ß": "ss",
        "ħ": "h",
        "ı": "i",
        "ł": "l",
        "đ": "d",
        "ð": "d",
        "þ": "th",
        "ø": "o",
        "æ": "ae",
        "œ": "oe",
    }
)
_PUNCT_SEP_RE = re.compile(r"[-–—'’‘\"`´/\\|_·•,;:.!?()\[\]{}]+")
_WS_RE = re.compile(r"\s+")
_WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)


def normalize_lang(raw: str | None, *, fallback: str = DEFAULT_LANGUAGE) -> str:
    """Normalize a locale string (e.g. ``de_DE``, ``mt-MT``, ``EN``) to a supported 2-letter code."""
    text = str(raw or "").strip().lower().replace("_", "-")
    if not text:
        return fallback if fallback in SUPPORTED_LANGUAGES else DEFAULT_LANGUAGE
    if text in SUPPORTED_LANGUAGES:
        return text
    primary = text.split("-", 1)[0]
    if primary in SUPPORTED_LANGUAGES:
        return primary
    return fallback if fallback in SUPPORTED_LANGUAGES else DEFAULT_LANGUAGE


def _strip_combining(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in nfkd if unicodedata.category(ch) != "Mn")


def fold_strip(text: str) -> str:
    """Fold diacritics/non-decomposing letters without expanding umlauts (``Ħobż`` -> ``hobz``)."""
    lowered = str(text or "").casefold().translate(_STRIP_MAP)
    stripped = _strip_combining(lowered)
    spaced = _PUNCT_SEP_RE.sub(" ", stripped)
    return _WS_RE.sub(" ", spaced).strip()


def fold_text(text: str) -> str:
    """Case-fold text, expand umlauts/szlig/Maltese ħ, strip diacritics, and normalize punctuation."""
    lowered = str(text or "").casefold().translate(_FOLD_MAP)
    stripped = _strip_combining(lowered)
    spaced = _PUNCT_SEP_RE.sub(" ", stripped)
    return _WS_RE.sub(" ", spaced).strip()


def fold_token_variants(token: str) -> set[str]:
    """Return both umlaut-stripped and umlaut-expanded folded forms of a token."""
    raw = str(token or "")
    out = {fold_strip(raw), fold_text(raw)}
    return {x for x in out if x}


def _compile_word_pat(folded_phrase: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![a-z0-9]){re.escape(folded_phrase)}(?![a-z0-9])")


_COMPOUND_SUFFIX_WORDS: frozenset[str] = frozenset(
    {
        "brot", "brote", "broetchen", "mehl", "salz", "zucker", "butter",
        "milch", "sahne", "kaese", "kase", "nuss", "nuesse", "nusse",
        "suppe", "salat", "torte", "kuchen", "sauce", "sosse", "nudeln",
        "reis", "fisch", "fleisch", "pilz", "pilze", "wein", "oel", "senf",
    }
)


_MEASUREMENT_NOISE_RE = re.compile(
    r"\b(?:(?:c|cuillere|cuilleres)\s+a\s+(?:soupe|cafe)|cucchiai[oi]?\s+da\s+minestra)\b"
)
_PASTA_MADRE_RE = re.compile(r"\bpasta\s+madre\b")
_EXACT_PRIMARY_WORDS: frozenset[str] = frozenset({"salad", "pasta", "soup", "bread", "rice"})


def strip_measurement_noise(text: str) -> str:
    """Remove folded culinary spoon-unit phrases that collide with food words (e.g. ``c. à soupe``)."""
    if not text:
        return ""
    return _WS_RE.sub(" ", _MEASUREMENT_NOISE_RE.sub(" ", text)).strip()


def _term_matches_haystack(term: str, combined: str, *, is_primary: bool = False) -> bool:
    if not term:
        return False
    if is_primary:
        if term in _COMPOUND_SUFFIX_WORDS:
            return bool(
                _compile_word_pat(term).search(combined)
                or re.search(rf"{re.escape(term)}(?![a-z0-9])", combined)
            )
        if term in _EXACT_PRIMARY_WORDS:
            return bool(_compile_word_pat(term).search(combined))
        if len(term) >= 3:
            return bool(re.search(rf"(?<![a-z0-9]){re.escape(term)}", combined))
        return bool(_compile_word_pat(term).search(combined))
    if _compile_word_pat(term).search(combined):
        return True
    if term in _COMPOUND_SUFFIX_WORDS and re.search(rf"{re.escape(term)}(?![a-z0-9])", combined):
        return True
    return False


@lru_cache(maxsize=1)
def load_thesaurus() -> dict[str, tuple[str, ...]]:
    """Load the shared multilingual culinary concept thesaurus (folded terms per concept)."""
    if not THESAURUS_PATH.is_file():
        return {}
    raw = json.loads(THESAURUS_PATH.read_text(encoding="utf-8"))
    concepts = raw.get("concepts") or {}
    out: dict[str, tuple[str, ...]] = {}
    for cid, words in concepts.items():
        seen: list[str] = []
        for w in words or ():
            for v in fold_token_variants(str(w)):
                if v and v not in seen:
                    seen.append(v)
        if seen:
            out[str(cid)] = tuple(seen)
    return out


@lru_cache(maxsize=1)
def _thesaurus_term_to_concepts() -> dict[str, tuple[str, ...]]:
    mapping: dict[str, list[str]] = {}
    for cid, words in load_thesaurus().items():
        for w in words:
            mapping.setdefault(w, []).append(cid)
    return {k: tuple(v) for k, v in mapping.items()}


def _simple_stems(folded_term: str) -> list[str]:
    t = folded_term.strip()
    if not t:
        return []
    out = [t]
    if " " not in t and len(t) > 3:
        if t.endswith("ies") and len(t) > 4:
            out.append(t[:-3] + "y")
        if t.endswith("es") and len(t) > 4:
            out.append(t[:-2])
        if t.endswith("en") and len(t) > 5:
            out.append(t[:-2])
        if t.endswith("s") and not t.endswith("ss"):
            out.append(t[:-1])
        if t.endswith("e") and len(t) > 4:
            out.append(t[:-1])
    return out


def expand_query_term(term: str) -> tuple[str, ...]:
    """Expand a single query/food term across all matching multilingual concept groups."""
    thes = load_thesaurus()
    term_map = _thesaurus_term_to_concepts()
    variants = set(fold_token_variants(term))
    expanded: list[str] = []
    seen: set[str] = set()

    def _add(val: str) -> None:
        if val and val not in seen:
            seen.add(val)
            expanded.append(val)

    for v in sorted(variants):
        _add(v)
    matched_concepts: set[str] = set()
    for v in list(variants):
        for cand in _simple_stems(v):
            for cid in term_map.get(cand, ()):
                matched_concepts.add(cid)
    for cid in sorted(matched_concepts):
        for word in thes.get(cid, ()):
            _add(word)
    return tuple(expanded)


def derive_concept_terms(text: str) -> list[str]:
    """Return cross-lingual single-word synonym terms for culinary concepts detected in *text*."""
    hay_f = strip_measurement_noise(fold_text(text))
    hay_s = strip_measurement_noise(fold_strip(text))
    if not hay_f and not hay_s:
        return []
    combined = f" {hay_f} {hay_s} "
    thes = load_thesaurus()
    found: list[str] = []
    seen: set[str] = set()
    for cid, words in thes.items():
        target_combined = _PASTA_MADRE_RE.sub(" ", combined) if cid == "pasta" else combined
        hit = False
        for w in words:
            if _compile_word_pat(w).search(target_combined):
                hit = True
                break
            if w in _COMPOUND_SUFFIX_WORDS and re.search(rf"{re.escape(w)}(?![a-z0-9])", target_combined):
                hit = True
                break
        if hit:
            for w in words:
                # Only emit single-word terms so multi-word phrases (e.g. "pasta madre")
                # cannot split into false standalone tokens in search_terms or FTS5.
                if " " not in w and w not in seen:
                    seen.add(w)
                    found.append(w)
    return found


def query_matches_haystack(query: str, haystack: str) -> bool:
    """Return True if every token in *query* matches *haystack* (diacritic- & language-agnostic)."""
    q_f = fold_text(query)
    if not q_f:
        return True
    hay_f = strip_measurement_noise(fold_text(haystack))
    hay_s = strip_measurement_noise(fold_strip(haystack))
    if not hay_f and not hay_s:
        return False
    combined = f" {hay_f} {hay_s} "
    tokens = [tok for tok in q_f.split() if tok]
    if not tokens:
        return True

    for tok in tokens:
        primaries = fold_token_variants(tok)
        syns = expand_query_term(tok)
        tok_combined = _PASTA_MADRE_RE.sub(" ", combined) if (tok in ("pasta", "spaghetti") and "madre" not in tokens) else combined
        matched = any(
            _term_matches_haystack(syn, tok_combined, is_primary=(syn in primaries))
            for syn in syns
        )
        if not matched:
            return False
    return True


@lru_cache(maxsize=16)
def get_ui_catalog(lang: str | None = None) -> dict[str, Any]:
    """Load the UI message catalog for *lang* (merged over English defaults)."""
    code = normalize_lang(lang)
    en_path = I18N_DIR / "en.json"
    base = json.loads(en_path.read_text(encoding="utf-8")) if en_path.is_file() else {}
    if code == "en":
        return base
    loc_path = I18N_DIR / f"{code}.json"
    if not loc_path.is_file():
        return base
    loc = json.loads(loc_path.read_text(encoding="utf-8"))
    return _deep_merge(base, loc)


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = _deep_merge(merged[k], v)
        else:
            merged[k] = v
    return merged


def t(lang: str | None, key: str, default: str | None = None, **kwargs: Any) -> str:
    """Look up a dotted UI translation key (e.g. ``'nav.recipes'``) with optional formatting."""
    cat = get_ui_catalog(lang)
    cur: Any = cat
    for part in str(key or "").split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            cur = None
            break
    if not isinstance(cur, str):
        # Fallback to English explicitly
        en_cur: Any = get_ui_catalog("en")
        for part in str(key or "").split("."):
            if isinstance(en_cur, dict) and part in en_cur:
                en_cur = en_cur[part]
            else:
                en_cur = None
                break
        cur = en_cur if isinstance(en_cur, str) else (default if default is not None else key)
    if kwargs:
        try:
            return cur.format(**kwargs)
        except Exception:
            return cur
    return cur


def get_allergen_labels(lang: str | None = None) -> dict[str, str]:
    """Return localized display labels for every allergen key."""
    cat = get_ui_catalog(lang)
    raw = cat.get("allergens") or {}
    return {str(k): str(v) for k, v in raw.items()}


def get_meal_slot_labels(lang: str | None = None) -> dict[str, str]:
    """Return localized labels for ``breakfast``, ``lunch``, ``dinner``, ``snack``."""
    cat = get_ui_catalog(lang)
    raw = cat.get("meal_slots") or {}
    return {str(k): str(v) for k, v in raw.items()}


def _split_cat_path(raw: str) -> tuple[str, str]:
    text = str(raw or "").strip()
    if not text:
        return "", ""
    p_raw, s_raw = text, ""
    for sep in ("/", "›"):
        if sep in text:
            p_raw, s_raw = text.split(sep, 1)
            break
    p_clean = p_raw.strip()
    aliases = {"breakfast": "Breakfast & Brunch", "pantry": "Pantry & Sauces"}
    parent = aliases.get(p_clean.lower(), p_clean)
    return parent, s_raw.strip()


def _cat_match_keys(courses: Iterable[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in courses or ():
        parent, sub = _split_cat_path(str(raw or ""))
        if parent:
            pk = parent.lower()
            if pk not in seen:
                seen.add(pk)
                out.append(pk)
        if parent and sub:
            fk = f"{parent} / {sub}".lower()
            if fk not in seen:
                seen.add(fk)
                out.append(fk)
    return out


def translate_course_display(lang: str | None, raw_path: str) -> str:
    """Translate ``'Category / Subcategory'`` to localized ``'Category › Subcategory'``."""
    parent, sub = _split_cat_path(raw_path)
    if not parent and not sub:
        return ""
    p_lbl = translate_enum_value(lang, "courses", parent) if parent else ""
    if not sub:
        return p_lbl
    s_lbl = translate_enum_value(lang, "subcategories", sub)
    return f"{p_lbl} › {s_lbl}" if p_lbl else s_lbl


def translate_enum_value(lang: str | None, section: str, value: str) -> str:
    """Translate a canonical facet value (course/subcategory/diet/difficulty/season) if known."""
    raw = str(value or "").strip()
    if not raw:
        return ""
    if section == "courses" and ("/" in raw or "›" in raw):
        parent, sub = _split_cat_path(raw)
        p_lbl = translate_enum_value(lang, "courses", parent) if parent else ""
        if not sub:
            return p_lbl
        s_lbl = translate_enum_value(lang, "subcategories", sub)
        return f"{p_lbl} › {s_lbl}" if p_lbl else s_lbl
    cat = get_ui_catalog(lang)
    table = cat.get(section) or {}
    low = raw.lower()
    if low in table:
        return str(table[low])
    return raw


def export_js_i18n_payload(lang: str | None = None) -> dict[str, Any]:
    """Build compact JSON-serializable runtime payload for Saffron HTML & Kitchen JS."""
    code = normalize_lang(lang)
    cat = get_ui_catalog(code)
    thes = load_thesaurus()
    return {
        "lang": code,
        "supportedLanguages": [LANGUAGE_META[c] for c in SUPPORTED_LANGUAGES],
        "messages": cat,
        "thesaurus": {cid: list(words) for cid, words in thes.items()},
    }


def load_all_recipe_translations(
    recipe_id: str,
    translations_root: Path | None,
) -> dict[str, dict[str, Any]]:
    """Load sidecar recipe overlays ``<translations_root>/<lang>/recipes/<recipe_id>.json``."""
    if not translations_root or not recipe_id:
        return {}
    root = Path(translations_root)
    if not root.is_dir():
        return {}
    out: dict[str, dict[str, Any]] = {}
    for code in SUPPORTED_LANGUAGES:
        cand = root / code / "recipes" / f"{recipe_id}.json"
        if not cand.is_file():
            continue
        try:
            data = json.loads(cand.read_text(encoding="utf-8"))
        except Exception:
            continue
        if isinstance(data, dict):
            out[code] = data
    return out


def collect_translation_file_paths(recipe_id: str, translations_root: Path | None) -> list[Path]:
    """Return existing sidecar translation paths so Sphinx can register dependencies."""
    if not translations_root or not recipe_id:
        return []
    root = Path(translations_root)
    if not root.is_dir():
        return []
    paths: list[Path] = []
    for code in SUPPORTED_LANGUAGES:
        cand = root / code / "recipes" / f"{recipe_id}.json"
        if cand.is_file():
            paths.append(cand)
    return paths


def _split_translated_ing_line(raw_line: str) -> tuple[str, str]:
    """Split translated ingredient text (without changing quantity) into ``(name, note)``."""
    text = str(raw_line or "").strip()
    if "," in text:
        name, note = text.split(",", 1)
        return name.strip(), note.strip()
    return text, ""


def _normalize_categories(raw: Any) -> list[str]:
    if raw is None:
        return []
    is_seq = isinstance(raw, (list, tuple))
    items = list(raw) if is_seq else [raw]
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        if item is None:
            continue
        s = str(item.get("@value") or item.get("name") or "").strip() if isinstance(item, dict) else str(item).strip()
        if not s:
            continue
        parts = [s] if is_seq else s.split(",")
        for part in parts:
            clean = part.strip()
            if not clean:
                continue
            parent, sub = _split_cat_path(clean)
            norm = f"{parent} / {sub}" if (parent and sub) else (parent or sub)
            low = norm.lower()
            if norm and low not in seen:
                seen.add(low)
                out.append(norm)
    return out


def apply_recipe_translation(
    model: dict[str, Any],
    trans: dict[str, Any] | None,
    lang: str,
) -> dict[str, Any]:
    """Overlay translated display text onto a recipe model while preserving original ``title`` & math."""
    out = dict(model)
    code = normalize_lang(lang)
    out["lang"] = code
    base_courses = _normalize_categories(model.get("courses") or model.get("course"))
    out["course_keys"] = [c.lower() for c in base_courses]
    out["course_key"] = out["course_keys"][0] if out["course_keys"] else ""
    out["category_keys"] = _cat_match_keys(base_courses)
    display_defaults = [translate_course_display(code, c) if ("/" in c or "›" in c) else c for c in base_courses]
    out["courses"] = display_defaults
    out["course"] = display_defaults[0] if display_defaults else ""
    out["difficulty_key"] = str(model.get("difficulty") or "").strip().lower()
    out["season_key"] = str(model.get("season") or "").strip().lower()

    if not isinstance(trans, dict) or not trans:
        out.setdefault("localized_name", "")
        out["has_translation"] = False
        return out

    # Preserve authentic original name as title; expose localizedName separately.
    orig_title = str(model.get("title") or "")
    loc_name = str(trans.get("localizedName") or trans.get("name") or "").strip()
    if loc_name and fold_text(loc_name) != fold_text(orig_title):
        out["localized_name"] = loc_name
    else:
        out["localized_name"] = ""

    if trans.get("subtitle"):
        out["subtitle"] = str(trans["subtitle"]).strip()
    if trans.get("description"):
        out["summary"] = str(trans["description"]).strip()
    if trans.get("recipeYield"):
        from .quantities import parse_servings

        y_raw = str(trans["recipeYield"]).strip()
        out["servings_raw"] = y_raw
        _num, y_unit = parse_servings(y_raw)
        if y_unit:
            out["yield_unit"] = y_unit
    if trans.get("recipeCategory") or base_courses:
        t_cats = _normalize_categories(trans.get("recipeCategory")) if trans.get("recipeCategory") else []
        loc_courses: list[str] = []
        seen_loc: set[str] = set()
        for idx, base_c in enumerate(base_courses):
            has_sub = "/" in base_c or "›" in base_c
            cand_raw = t_cats[idx] if idx < len(t_cats) else ""
            if cand_raw and (not has_sub or "/" in cand_raw or "›" in cand_raw):
                val = translate_course_display(code, cand_raw) if ("/" in cand_raw or "›" in cand_raw) else cand_raw
            else:
                val = translate_course_display(code, base_c)
            low = val.lower()
            if val and low not in seen_loc:
                seen_loc.add(low)
                loc_courses.append(val)
        for extra in t_cats[len(base_courses) :]:
            val = translate_course_display(code, extra) if ("/" in extra or "›" in extra) else extra
            low = val.lower()
            if val and low not in seen_loc:
                seen_loc.add(low)
                loc_courses.append(val)
        if loc_courses:
            out["courses"] = loc_courses
            out["course"] = loc_courses[0]
    if trans.get("recipeCuisine"):
        out["cuisine"] = str(trans["recipeCuisine"]).strip()
    if trans.get("difficulty"):
        out["difficulty"] = str(trans["difficulty"]).strip()
    if trans.get("season"):
        out["season"] = str(trans["season"]).strip()
    if trans.get("imageCaption"):
        out["image_alt"] = str(trans["imageCaption"]).strip()

    kw = trans.get("keywords")
    if isinstance(kw, list):
        out["translated_tags"] = [str(x).strip() for x in kw if str(x).strip()]
    elif isinstance(kw, str) and kw.strip():
        out["translated_tags"] = [x.strip() for x in kw.split(",") if x.strip()]

    # Overlay ingredient text by index while strictly preserving numeric quantity & scaling
    t_ings = trans.get("recipeIngredient")
    t_groups = trans.get("ingredientGroups")
    if isinstance(t_ings, list) and t_ings and len(t_ings) == len(model.get("ingredients") or []):
        new_ings: list[dict[str, Any]] = []
        for idx, base_ing in enumerate(model["ingredients"]):
            ing_copy = dict(base_ing)
            raw_t = t_ings[idx]
            if isinstance(raw_t, dict):
                if raw_t.get("name"):
                    ing_copy["name"] = str(raw_t["name"]).strip()
                if "note" in raw_t:
                    ing_copy["note"] = str(raw_t["note"] or "").strip()
                if raw_t.get("group"):
                    ing_copy["group"] = str(raw_t["group"]).strip()
            else:
                from .quantities import parse_ingredient_line

                parsed = parse_ingredient_line(str(raw_t), group=str(ing_copy.get("group") or ""), index=idx)
                if parsed is not None and parsed.name:
                    ing_copy["name"] = parsed.name
                    ing_copy["note"] = parsed.note
                else:
                    nm, nt = _split_translated_ing_line(str(raw_t))
                    if nm:
                        ing_copy["name"] = nm
                        ing_copy["note"] = nt
            new_ings.append(ing_copy)

        if isinstance(t_groups, list) and t_groups:
            cursor = 0
            for grp in t_groups:
                if isinstance(grp, dict) and grp.get("name") and grp.get("count"):
                    cnt = int(grp["count"])
                    gname = str(grp["name"]).strip()
                    for pos in range(cursor, min(cursor + cnt, len(new_ings))):
                        new_ings[pos]["group"] = gname
                    cursor += cnt
        out["ingredients"] = new_ings

    t_steps = trans.get("recipeInstructions")
    if isinstance(t_steps, list) and t_steps:
        steps_out: list[str] = []
        notes_out: list[dict[str, str]] = []
        for item in t_steps:
            if isinstance(item, dict):
                itype = str(item.get("@type") or "")
                if itype == "HowToTip":
                    txt = str(item.get("text") or "").strip()
                    if txt:
                        notes_out.append(
                            {
                                "note_type": str(item.get("additionalType") or "tip").strip().lower(),
                                "title": str(item.get("name") or t(code, "notes.default")).strip(),
                                "text": txt,
                            }
                        )
                elif itype == "HowToSection" and isinstance(item.get("itemListElement"), list):
                    for sub in item["itemListElement"]:
                        if isinstance(sub, dict) and sub.get("text"):
                            steps_out.append(str(sub["text"]).strip())
                        elif isinstance(sub, str) and sub.strip():
                            steps_out.append(sub.strip())
                else:
                    txt = str(item.get("text") or "").strip()
                    if txt:
                        steps_out.append(txt)
            elif isinstance(item, str) and item.strip():
                steps_out.append(item.strip())
        if steps_out:
            out["steps"] = steps_out
        if notes_out:
            out["notes"] = notes_out

    t_notes = trans.get("notes")
    if isinstance(t_notes, list) and t_notes:
        parsed_notes: list[dict[str, str]] = []
        for n in t_notes:
            if isinstance(n, dict) and n.get("text"):
                parsed_notes.append(
                    {
                        "note_type": str(n.get("note_type") or n.get("additionalType") or "tip").strip().lower(),
                        "title": str(n.get("title") or n.get("name") or t(code, "notes.default")).strip(),
                        "text": str(n["text"]).strip(),
                    }
                )
        if parsed_notes:
            out["notes"] = parsed_notes

    t_tools = trans.get("tool")
    if isinstance(t_tools, list) and t_tools:
        eq: list[str] = []
        for tool in t_tools:
            if isinstance(tool, dict) and tool.get("name"):
                eq.append(str(tool["name"]).strip())
            elif isinstance(tool, str) and tool.strip():
                eq.append(tool.strip())
        if eq:
            out["equipment"] = eq

    out["has_translation"] = True
    return out


def build_recipe_search_terms(
    *,
    title: str,
    alternate_names: Iterable[str] = (),
    localized_names: dict[str, str] | None = None,
    tags: Iterable[str] = (),
    ingredients: Iterable[Any] = (),
    cuisine: str = "",
    course: str = "",
    courses: Iterable[str] = (),
    translations: dict[str, dict[str, Any]] | None = None,
) -> list[str]:
    """Assemble folded original, alternate, translated, and concept terms for cross-lingual search."""
    raw_chunks: list[str] = [title, cuisine]
    course_inputs: list[str] = [str(c) for c in (courses or ()) if c]
    if course:
        course_inputs.append(str(course))
    has_subcat = False
    for c_item in course_inputs:
        cp, cs = _split_cat_path(c_item)
        if cs:
            has_subcat = True
            raw_chunks.append(cs)
            for lcode in SUPPORTED_LANGUAGES:
                raw_chunks.append(translate_enum_value(lcode, "subcategories", cs))
            if cp and "&" not in cp:
                raw_chunks.append(cp)
        elif cp and "&" not in cp:
            raw_chunks.append(cp)
            for lcode in SUPPORTED_LANGUAGES:
                raw_chunks.append(translate_enum_value(lcode, "courses", cp))
    raw_chunks.extend(str(a) for a in (alternate_names or ()) if a)
    if isinstance(localized_names, dict):
        raw_chunks.extend(str(v) for v in localized_names.values() if v)
    raw_chunks.extend(str(tg) for tg in (tags or ()) if tg)
    for ing in ingredients or ():
        if isinstance(ing, dict):
            raw_chunks.append(str(ing.get("name") or ""))
        else:
            raw_chunks.append(str(ing or ""))
    if isinstance(translations, dict):
        for tr in translations.values():
            if not isinstance(tr, dict):
                continue
            for field in ("localizedName", "name", "recipeCuisine"):
                if tr.get(field):
                    raw_chunks.append(str(tr[field]))
            if tr.get("recipeCategory"):
                for cat_raw in _normalize_categories(tr["recipeCategory"]):
                    tr_p, tr_s = _split_cat_path(cat_raw)
                    if tr_s:
                        raw_chunks.append(tr_s)
                        if tr_p and "&" not in tr_p:
                            raw_chunks.append(tr_p)
                    elif not has_subcat and tr_p and "&" not in tr_p:
                        raw_chunks.append(tr_p)
            kw = tr.get("keywords")
            if isinstance(kw, list):
                raw_chunks.extend(str(k) for k in kw if k)
            elif isinstance(kw, str):
                raw_chunks.append(kw)
            for ti in tr.get("recipeIngredient") or ():
                if isinstance(ti, dict):
                    raw_chunks.append(str(ti.get("name") or ""))
                else:
                    raw_chunks.append(str(ti or ""))

    cleaned_chunks_s = [strip_measurement_noise(fold_strip(c)) for c in raw_chunks if c]
    cleaned_chunks_f = [strip_measurement_noise(fold_text(c)) for c in raw_chunks if c]
    joined = " ".join(c for c in cleaned_chunks_s if c)
    terms: list[str] = []
    seen: set[str] = set()

    def _add(val: str) -> None:
        if val and val not in seen:
            seen.add(val)
            terms.append(val)

    for cs, cf in zip(cleaned_chunks_s, cleaned_chunks_f):
        _add(cs)
        _add(cf)
    for tok in _WORD_RE.findall(_PASTA_MADRE_RE.sub(" ", joined)):
        for v in fold_token_variants(tok):
            if len(v) >= 2:
                _add(v)
    for c_term in derive_concept_terms(joined):
        _add(c_term)
    return terms
