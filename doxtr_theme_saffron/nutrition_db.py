"""Offline ingredient nutrition database, importers, matcher, and calculator.

Supports a layered lookup strategy (Option C — Hybrid):
1. Project pantry overrides/aliases (``pantry.json`` / ``pantry.yaml``)
2. User-imported SQLite database (USDA FoodData Central, BLS 4.0, CSV/JSON/YAML)
3. Bundled curated culinary base DB (``data/base_ingredients.json``, USDA CC0 1.0)

Plus optional live Open Food Facts search/barcode helper for authoring time.
Zero Sphinx dependencies so both CLI tools and tests can import this directly.
"""

from __future__ import annotations

import csv
import difflib
import io
import json
import re
import sqlite3
import unicodedata
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from .quantities import (
    convert_unit,
    format_nutrient,
    format_number,
    parse_quantity,
    parse_weight_grams,
)

DEFAULT_NUTRITION_FIELDS: tuple[str, ...] = (
    "calories",
    "proteinContent",
    "carbohydrateContent",
    "fatContent",
    "fiberContent",
    "sodiumContent",
)

NUTRIENT_META: dict[str, tuple[str, str]] = {
    "calories": ("Calories", "kcal"),
    "proteinContent": ("Protein", "g"),
    "carbohydrateContent": ("Carbs", "g"),
    "fatContent": ("Fat", "g"),
    "saturatedFatContent": ("Saturated Fat", "g"),
    "fiberContent": ("Fiber", "g"),
    "sugarContent": ("Sugar", "g"),
    "sodiumContent": ("Sodium", "mg"),
    "cholesterolContent": ("Cholesterol", "mg"),
}

_FLAT_KEY_TO_SCHEMA: dict[str, str] = {
    "calories": "calories",
    "calorie": "calories",
    "kcal": "calories",
    "energy": "calories",
    "energy_kcal": "calories",
    "protein": "proteinContent",
    "proteins": "proteinContent",
    "proteincontent": "proteinContent",
    "protein_g": "proteinContent",
    "carbs": "carbohydrateContent",
    "carb": "carbohydrateContent",
    "carbohydrate": "carbohydrateContent",
    "carbohydrates": "carbohydrateContent",
    "carbohydratecontent": "carbohydrateContent",
    "carbs_g": "carbohydrateContent",
    "fat": "fatContent",
    "total_fat": "fatContent",
    "fatcontent": "fatContent",
    "fat_g": "fatContent",
    "saturated_fat": "saturatedFatContent",
    "saturatedfat": "saturatedFatContent",
    "saturatedfatcontent": "saturatedFatContent",
    "sat_fat": "saturatedFatContent",
    "fiber": "fiberContent",
    "fibre": "fiberContent",
    "fibercontent": "fiberContent",
    "fiber_g": "fiberContent",
    "sugar": "sugarContent",
    "sugars": "sugarContent",
    "sugarcontent": "sugarContent",
    "sugar_g": "sugarContent",
    "sodium": "sodiumContent",
    "sodiumcontent": "sodiumContent",
    "sodium_mg": "sodiumContent",
    "cholesterol": "cholesterolContent",
    "cholesterolcontent": "cholesterolContent",
    "cholesterol_mg": "cholesterolContent",
}

DEFAULT_DB_PATH: Path = Path.home() / ".cache" / "doxtr-saffron" / "nutrition.db"
BUNDLED_BASE_DB_PATH: Path = Path(__file__).resolve().parent / "data" / "base_ingredients.json"
USDA_DOWNLOADS_PAGE: str = "https://fdc.nal.usda.gov/download-datasets"
USDA_SR_LEGACY_JSON_URL: str = (
    "https://fdc.nal.usda.gov/fdc-datasets/FoodData_Central_sr_legacy_food_json_2018-04.zip"
)
BUNDLED_SOURCE_LABEL: str = "USDA FoodData Central (CC0 1.0)"
_HTTP_USER_AGENT: str = "doxtr-theme-saffron/0.4.0 (https://github.com/doxtr-eu/doxtr-theme-saffron)"

_VOLUME_PORTION_ML: dict[str, float] = {
    "cup": 236.5882365,
    "tbsp": 14.78676478125,
    "tsp": 4.92892159375,
    "fl oz": 29.5735295625,
    "ml": 1.0,
    "el": 15.0,
    "tl": 5.0,
}

_UNIT_SINGULAR: dict[str, str] = {
    "balls": "ball",
    "cloves": "clove",
    "heads": "head",
    "sprigs": "sprig",
    "leaves": "leaf",
    "stalks": "stalk",
    "slices": "slice",
    "cans": "can",
    "bunches": "bunch",
    "jars": "jar",
    "wedges": "wedge",
    "cups": "cup",
    "tablespoons": "tbsp",
    "tablespoon": "tbsp",
    "teaspoons": "tsp",
    "teaspoon": "tsp",
    "pieces": "piece",
    "sticks": "stick",
    "packs": "pack",
    "packets": "packet",
    "cubes": "cube",
    "fillets": "fillet",
    "blocks": "block",
    "shots": "shot",
    "eggs": "egg",
    "pods": "pod",
    "strands": "strand",
    "zehen": "clove",
    "zehe": "clove",
    "scheiben": "slice",
    "scheibe": "slice",
    "zweige": "sprig",
    "zweig": "sprig",
    "blatter": "leaf",
    "blatt": "leaf",
    "stangen": "stalk",
    "stange": "stalk",
    "dosen": "can",
    "dose": "can",
    "eier": "egg",
    "ei": "egg",
}

_SIZE_TOKENS: tuple[str, ...] = ("extra-large", "extra large", "large", "medium", "small")
_LEADING_UNIT_TOKENS: frozenset[str] = frozenset(
    {
        "ball",
        "balls",
        "clove",
        "cloves",
        "head",
        "heads",
        "sprig",
        "sprigs",
        "leaf",
        "leaves",
        "stalk",
        "stalks",
        "slice",
        "slices",
        "can",
        "cans",
        "bunch",
        "bunches",
        "jar",
        "jars",
        "wedge",
        "wedges",
        "fillet",
        "fillets",
        "stick",
        "sticks",
        "block",
        "blocks",
        "cube",
        "cubes",
        "pack",
        "packet",
    }
)

_PREP_WORDS_RE = re.compile(
    r"\b(?:"
    r"extra[\s-]+virgin|room\s+temperature|patted\s+dry|very\s+soft|gently\s+crumbled|"
    r"freshly\s+ground|freshly\s+brewed|finely\s+diced|finely\s+chopped|finely\s+grated|"
    r"finely\s+minced|finely\s+julienned|thinly\s+sliced|roughly\s+chopped|"
    r"fresh|freshly|organic|fine|coarse|flaky|warm|cold|lukewarm|hot|softened|melted|"
    r"cubed|minced|diced|sliced|chopped|grated|crumbled|toasted|peeled|pitted|halved|"
    r"quartered|trimmed|scrubbed|unbleached|stoneground|bronze[\s-]+die|free[\s-]+range|"
    r"extra[\s-]+firm|full[\s-]+fat|finely|thinly|roughly|drained|rinsed|lightly|barely|"
    r"ripe|strong|pure|good[\s-]+quality|active|cultured|unsalted|shelled|blanched|"
    r"slivered|juiced|zested|sifted|divided|crushed|packed|plus\s+more"
    r")\b",
    re.IGNORECASE,
)

_NON_CONSUMED_MEDIUM_RE = re.compile(
    r"\b(?:"
    r"salted\s+boiling\s+water|boiling\s+water|water\s+for\s+boiling|pasta\s+water|"
    r"ice\s+water|oil\s+for\s+deep[\s-]*frying|for\s+deep[\s-]*frying|"
    r"kojwasser|kochwasser|nudelwasser"
    r")\b",
    re.IGNORECASE,
)

_RAW_CUES = frozenset({"raw", "dry", "uncooked", "dried"})
_COOKED_CUES = frozenset({"cooked", "boiled", "steamed", "roasted", "baked", "grilled", "fried", "braised"})

_BUNDLED_CACHE: list[FoodRecord] | None = None


@dataclass(frozen=True)
class FoodRecord:
    """Canonical per-100 g ingredient nutrition record."""

    id: str
    name: str
    source: str
    per_100g: dict[str, float]
    aliases: tuple[str, ...] = ()
    density_g_per_ml: float | None = None
    portions: dict[str, float] = field(default_factory=dict)
    cooked_yield_factor: float = 1.0
    source_id: str = ""
    category: str = ""
    skip: bool = False

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "name": self.name,
            "source": self.source,
            "per_100g": dict(self.per_100g),
            "aliases": list(self.aliases),
            "density_g_per_ml": self.density_g_per_ml,
            "portions": dict(self.portions),
        }
        if self.cooked_yield_factor != 1.0:
            out["cooked_yield_factor"] = self.cooked_yield_factor
        if self.source_id:
            out["source_id"] = self.source_id
        if self.category:
            out["category"] = self.category
        if self.skip:
            out["skip"] = True
        return out


def _slugify(text: str) -> str:
    norm = normalize_text(text)
    return re.sub(r"[^a-z0-9]+", "-", norm).strip("-") or "ingredient"


def normalize_text(text: str) -> str:
    """Lowercase, fold German umlauts and diacritics, strip punctuation, collapse spaces."""
    s = str(text or "").strip().lower()
    if not s:
        return ""
    s = (
        s.replace("ä", "ae")
        .replace("ö", "oe")
        .replace("ü", "ue")
        .replace("ß", "ss")
        .replace("'", "")
        .replace("’", "")
        .replace("`", "")
    )
    decomposed = unicodedata.normalize("NFKD", s)
    ascii_folded = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    cleaned = re.sub(r"[^a-z0-9%\s-]+", " ", ascii_folded)
    cleaned = cleaned.replace("-", " ")
    return re.sub(r"\s+", " ", cleaned).strip()


def _normalize_unit_key(raw: str | None) -> str:
    low = re.sub(r"\s+", " ", str(raw or "").strip().lower().rstrip("."))
    if low == "fl. oz":
        return "fl oz"
    return _UNIT_SINGULAR.get(low, low)


def _singularize_word(word: str) -> str:
    w = word.strip().lower()
    if w in _UNIT_SINGULAR:
        return _UNIT_SINGULAR[w]
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 3 and w.endswith("es") and w.endswith(("ches", "shes", "sses", "oes", "xes")):
        return w[:-2]
    if len(w) > 2 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def is_non_consumed_medium(name: str, note: str = "") -> bool:
    """Return True for cooking mediums drained/discarded rather than eaten (e.g. pasta water)."""
    n_text = str(name or "").strip()
    if _NON_CONSUMED_MEDIUM_RE.search(n_text):
        return True
    combined = f"{n_text} {note or ''}".strip()
    if re.search(r"\bfor\s+(?:boiling|deep[\s-]*frying|blanching)\b", combined, re.IGNORECASE):
        return True
    return False


def _parse_float_loose(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        fv = float(val)
        return fv if fv == fv else None
    s = str(val).strip()
    if not s or s.lower() in {"-", "—", "tr", "trace", "n.b.", "nb", "n/a", "na", "null", "none", "<0.1"}:
        return None
    s = re.sub(r"\s*(?:kcal|kj|mg|ug|µg|g)\s*$", "", s, flags=re.IGNORECASE).strip()
    s = s.lstrip("<>~").strip()
    if "," in s and "." not in s:
        s = s.replace(",", ".")
    elif "," in s and "." in s:
        # Handle European 1.234,56 vs US 1,234.56
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    try:
        fv = float(s)
        return fv if fv == fv else None
    except ValueError:
        return None


def _normalize_per_100g(raw_dict: dict[str, Any]) -> dict[str, float]:
    out: dict[str, float] = {}
    for k, v in raw_dict.items():
        fv = _parse_float_loose(v)
        if fv is None or fv < 0:
            continue
        sk = _FLAT_KEY_TO_SCHEMA.get(str(k).strip().lower())
        if sk is None and k in NUTRIENT_META:
            sk = k
        if sk:
            out[sk] = round(fv, 4)
    return out


def _record_from_dict(raw: dict[str, Any], *, default_source: str, fallback_id: str = "") -> FoodRecord:
    name = str(raw.get("name") or fallback_id or "Unnamed Ingredient").strip()
    rec_id = str(raw.get("id") or fallback_id or _slugify(name)).strip()
    source = str(raw.get("source") or default_source).strip()
    if isinstance(raw.get("per_100g"), dict):
        per_100g = _normalize_per_100g(raw["per_100g"])
    else:
        per_100g = _normalize_per_100g(raw)
    aliases_raw = raw.get("aliases") or []
    if isinstance(aliases_raw, str):
        aliases = tuple(a.strip() for a in aliases_raw.split(",") if a.strip())
    else:
        aliases = tuple(str(a).strip() for a in aliases_raw if str(a).strip())
    density = _parse_float_loose(raw.get("density_g_per_ml") or raw.get("density"))
    if density is not None and density <= 0:
        density = None
    portions: dict[str, float] = {}
    if isinstance(raw.get("portions"), dict):
        for pk, pv in raw["portions"].items():
            pf = _parse_float_loose(pv)
            if pf is not None and pf > 0:
                portions[_normalize_unit_key(str(pk))] = round(pf, 3)
    yield_f = _parse_float_loose(raw.get("cooked_yield_factor"))
    if yield_f is None or yield_f <= 0:
        yield_f = 1.0
    src_id = str(raw.get("source_id") or raw.get("fdc_id") or raw.get("bls_code") or "").strip()
    category = str(raw.get("category") or "").strip()
    skip = bool(raw.get("skip", False))
    return FoodRecord(
        id=rec_id,
        name=name,
        source=source,
        per_100g=per_100g,
        aliases=aliases,
        density_g_per_ml=density,
        portions=portions,
        cooked_yield_factor=yield_f,
        source_id=src_id,
        category=category,
        skip=skip,
    )


def _load_structured_file(path: Path) -> Any:
    suffix = path.suffix.lower()
    raw_text = path.read_text(encoding="utf-8-sig")
    if suffix in (".yaml", ".yml"):
        try:
            import yaml
        except ImportError as exc:
            raise ImportError(
                f"Reading YAML file {path} requires PyYAML (`pip install pyyaml`)."
            ) from exc
        return yaml.safe_load(raw_text)
    return json.loads(raw_text)


def load_bundled_ingredients() -> list[FoodRecord]:
    """Load the bundled USDA-grounded base ingredient catalog (cached)."""
    global _BUNDLED_CACHE
    if _BUNDLED_CACHE is not None:
        return list(_BUNDLED_CACHE)
    if not BUNDLED_BASE_DB_PATH.is_file():
        _BUNDLED_CACHE = []
        return []
    payload = json.loads(BUNDLED_BASE_DB_PATH.read_text(encoding="utf-8"))
    source = str(payload.get("source") or BUNDLED_SOURCE_LABEL)
    items = [
        _record_from_dict(raw, default_source=source)
        for raw in payload.get("ingredients") or []
        if isinstance(raw, dict)
    ]
    _BUNDLED_CACHE = items
    return list(items)


def load_pantry_file(path: Path | str) -> tuple[list[FoodRecord], dict[str, str], set[str]]:
    """Load project-local pantry overrides, alias redirects, and skip entries."""
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"Pantry file not found: {p}")
    data = _load_structured_file(p)
    if not isinstance(data, dict):
        if isinstance(data, list):
            foods = [
                _record_from_dict(it, default_source="Project Pantry")
                for it in data
                if isinstance(it, dict)
            ]
            return foods, {}, set()
        raise ValueError(f"Unsupported pantry structure in {p}: expected mapping or list.")

    default_source = str(data.get("source") or "Project Pantry").strip()
    foods: list[FoodRecord] = []
    raw_ings = data.get("ingredients")
    if isinstance(raw_ings, list):
        for it in raw_ings:
            if isinstance(it, dict):
                foods.append(_record_from_dict(it, default_source=default_source))
    elif isinstance(raw_ings, dict):
        for k, v in raw_ings.items():
            if isinstance(v, dict):
                foods.append(_record_from_dict(v, default_source=default_source, fallback_id=str(k)))

    alias_map: dict[str, str] = {}
    if isinstance(data.get("aliases"), dict):
        for k, target in data["aliases"].items():
            nk = normalize_text(str(k))
            if nk and str(target).strip():
                alias_map[nk] = str(target).strip()

    skip_set: set[str] = set()
    for item in data.get("skip") or []:
        ns = normalize_text(str(item))
        if ns:
            skip_set.add(ns)

    return foods, alias_map, skip_set


def save_food_to_pantry(pantry_path: Path | str, food: FoodRecord) -> None:
    """Create or update *food* inside a JSON or YAML pantry file."""
    p = Path(pantry_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.is_file():
        existing = _load_structured_file(p)
        if not isinstance(existing, dict):
            existing = {"ingredients": existing if isinstance(existing, list) else []}
    else:
        existing = {
            "schema_version": 1,
            "source": "Project Pantry",
            "ingredients": [],
            "aliases": {},
            "skip": [],
        }

    ing_list = existing.get("ingredients")
    if isinstance(ing_list, dict):
        ing_list[food.id] = food.to_dict()
    else:
        items = list(ing_list) if isinstance(ing_list, list) else []
        replaced = False
        for i, item in enumerate(items):
            if isinstance(item, dict) and str(item.get("id") or "") == food.id:
                items[i] = food.to_dict()
                replaced = True
                break
        if not replaced:
            items.append(food.to_dict())
        existing["ingredients"] = items

    if p.suffix.lower() in (".yaml", ".yml"):
        try:
            import yaml
        except ImportError as exc:
            raise ImportError(
                f"Writing YAML file {p} requires PyYAML (`pip install pyyaml`)."
            ) from exc
        p.write_text(yaml.safe_dump(existing, sort_keys=False, allow_unicode=True), encoding="utf-8")
    else:
        p.write_text(json.dumps(existing, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# SQLite Database Storage & Bulk Importers
# ---------------------------------------------------------------------------
def init_nutrition_db(db_path: Path | str) -> sqlite3.Connection:
    """Open (and initialize schema for) a local SQLite nutrition database."""
    p = Path(db_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p))
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS foods (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            norm_name TEXT NOT NULL,
            source TEXT NOT NULL,
            source_id TEXT DEFAULT '',
            category TEXT DEFAULT '',
            per_100g_json TEXT NOT NULL,
            density_g_per_ml REAL,
            portions_json TEXT NOT NULL,
            cooked_yield_factor REAL DEFAULT 1.0,
            skip INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS aliases (
            norm_alias TEXT NOT NULL,
            raw_alias TEXT NOT NULL,
            food_id TEXT NOT NULL,
            PRIMARY KEY (norm_alias, food_id),
            FOREIGN KEY (food_id) REFERENCES foods(id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_foods_norm_name ON foods(norm_name);
        CREATE INDEX IF NOT EXISTS idx_aliases_norm ON aliases(norm_alias);
        """
    )
    return conn


def upsert_foods(
    conn: sqlite3.Connection,
    foods: Iterable[FoodRecord],
    *,
    source_meta: dict[str, str] | None = None,
) -> int:
    """Insert or update food records and their aliases in SQLite."""
    count = 0
    with conn:
        for food in foods:
            norm_name = normalize_text(food.name)
            conn.execute(
                """
                INSERT INTO foods (
                    id, name, norm_name, source, source_id, category,
                    per_100g_json, density_g_per_ml, portions_json,
                    cooked_yield_factor, skip
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name=excluded.name,
                    norm_name=excluded.norm_name,
                    source=excluded.source,
                    source_id=excluded.source_id,
                    category=excluded.category,
                    per_100g_json=excluded.per_100g_json,
                    density_g_per_ml=excluded.density_g_per_ml,
                    portions_json=excluded.portions_json,
                    cooked_yield_factor=excluded.cooked_yield_factor,
                    skip=excluded.skip
                """,
                (
                    food.id,
                    food.name,
                    norm_name,
                    food.source,
                    food.source_id,
                    food.category,
                    json.dumps(food.per_100g, ensure_ascii=False),
                    food.density_g_per_ml,
                    json.dumps(food.portions, ensure_ascii=False),
                    float(food.cooked_yield_factor or 1.0),
                    1 if food.skip else 0,
                ),
            )
            conn.execute("DELETE FROM aliases WHERE food_id = ?", (food.id,))
            seen_norm: set[str] = set()
            for raw_alias in (food.name, *food.aliases):
                na = normalize_text(raw_alias)
                if na and na not in seen_norm:
                    seen_norm.add(na)
                    conn.execute(
                        "INSERT OR REPLACE INTO aliases (norm_alias, raw_alias, food_id) VALUES (?, ?, ?)",
                        (na, raw_alias, food.id),
                    )
            count += 1
        if source_meta:
            for k, v in source_meta.items():
                conn.execute(
                    "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                    (str(k), str(v)),
                )
    return count


def _http_get_bytes(url: str, timeout: int = 20) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": _HTTP_USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def resolve_latest_usda_zip_url(dataset: str = "foundation", timeout: int = 20) -> str:
    """Resolve the latest USDA FoodData Central JSON ZIP URL for Foundation or SR Legacy."""
    ds = str(dataset or "foundation").strip().lower()
    if ds in ("sr-legacy", "sr_legacy", "srlegacy", "sr"):
        return USDA_SR_LEGACY_JSON_URL
    html = _http_get_bytes(USDA_DOWNLOADS_PAGE, timeout=timeout).decode("utf-8", errors="replace")
    matches = sorted(
        set(
            re.findall(
                r"(?:https://fdc\.nal\.usda\.gov)?(/fdc-datasets/FoodData_Central_foundation_food_json_[^\"'\s<>]+\.zip)",
                html,
            )
        )
    )
    if not matches:
        raise RuntimeError(
            f"Could not locate a Foundation Foods JSON download link on {USDA_DOWNLOADS_PAGE}."
        )
    return "https://fdc.nal.usda.gov" + matches[-1]


def download_file(url: str, dest: Path | str, timeout: int = 60) -> Path:
    """Download *url* to *dest* using stdlib urllib."""
    out = Path(dest)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(_http_get_bytes(url, timeout=timeout))
    return out


_USDA_NUTRIENT_PRIORITY: dict[str, tuple[str, ...]] = {
    "calories": ("208", "957", "958"),
    "proteinContent": ("203",),
    "carbohydrateContent": ("205", "205.2"),
    "fatContent": ("204",),
    "saturatedFatContent": ("606",),
    "fiberContent": ("291", "293"),
    "sugarContent": ("269", "269.3"),
    "sodiumContent": ("307",),
    "cholesterolContent": ("601",),
}


def _extract_usda_portions(food_obj: dict[str, Any]) -> tuple[dict[str, float], float | None]:
    portions: dict[str, float] = {}
    density_samples: list[float] = []
    for p in food_obj.get("foodPortions") or []:
        if not isinstance(p, dict):
            continue
        gram_w = _parse_float_loose(p.get("gramWeight"))
        if gram_w is None or gram_w <= 0:
            continue
        amt = _parse_float_loose(p.get("amount")) or _parse_float_loose(p.get("value")) or 1.0
        if amt <= 0:
            amt = 1.0
        per_one = gram_w / amt

        mu = p.get("measureUnit") if isinstance(p.get("measureUnit"), dict) else {}
        abbr = str(mu.get("abbreviation") or "").strip().lower()
        mname = str(mu.get("name") or "").strip().lower()
        modifier = str(p.get("modifier") or "").strip().lower()

        candidates: list[str] = []
        if abbr and abbr != "undetermined":
            candidates.append(abbr)
        if mname and mname != "undetermined":
            candidates.append(mname)
        if modifier:
            first_word = modifier.split(",")[0].strip()
            candidates.append(first_word)
            for size_tok in _SIZE_TOKENS:
                if size_tok in modifier:
                    candidates.append(size_tok)
                    break

        for cand in candidates:
            key = _normalize_unit_key(cand)
            if not key or key in {"racc", "undetermined", "quantity not specified"}:
                continue
            portions.setdefault(key, round(per_one, 3))
            if key in _VOLUME_PORTION_ML:
                d = per_one / _VOLUME_PORTION_ML[key]
                if 0.05 <= d <= 2.5:
                    density_samples.append(d)
    density = round(sum(density_samples) / len(density_samples), 4) if density_samples else None
    return portions, density


def import_usda_json(
    source_path: Path | str,
    db_path: Path | str,
    *,
    source_label: str = "USDA FoodData Central (CC0 1.0)",
) -> dict[str, Any]:
    """Import a USDA FoodData Central Foundation Foods or SR Legacy JSON/ZIP file into SQLite."""
    src = Path(source_path)
    if not src.is_file():
        raise FileNotFoundError(f"USDA dataset file not found: {src}")

    if src.suffix.lower() == ".zip":
        with zipfile.ZipFile(src) as zf:
            members = [m for m in zf.namelist() if m.lower().endswith(".json")]
            if not members:
                raise ValueError(f"No JSON member found inside {src}")
            payload = json.loads(zf.read(members[0]).decode("utf-8"))
    else:
        payload = json.loads(src.read_text(encoding="utf-8"))

    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict):
        items = (
            payload.get("FoundationFoods")
            or payload.get("SRLegacyFoods")
            or payload.get("BrandedFoods")
            or []
        )
    else:
        items = []

    records: list[FoodRecord] = []
    portions_total = 0
    skipped_incomplete = 0
    for obj in items:
        if not isinstance(obj, dict):
            continue
        desc = str(obj.get("description") or "").strip()
        if not desc:
            continue
        fdc_id = str(obj.get("fdcId") or obj.get("ndbNumber") or "").strip()
        rec_id = f"usda-{fdc_id}" if fdc_id else f"usda-{_slugify(desc)}"

        by_num: dict[str, float] = {}
        for fn in obj.get("foodNutrients") or []:
            if not isinstance(fn, dict):
                continue
            amt = _parse_float_loose(fn.get("amount"))
            if amt is None:
                continue
            nutr = fn.get("nutrient") if isinstance(fn.get("nutrient"), dict) else {}
            num = str(nutr.get("number") or "").strip()
            if num and num not in by_num:
                by_num[num] = amt

        per_100g: dict[str, float] = {}
        for sk, nums in _USDA_NUTRIENT_PRIORITY.items():
            for num in nums:
                if num in by_num:
                    per_100g[sk] = round(by_num[num], 4)
                    break
        if "calories" not in per_100g and "268" in by_num:
            per_100g["calories"] = round(by_num["268"] / 4.184, 2)
        if not per_100g or "calories" not in per_100g:
            skipped_incomplete += 1
            continue

        portions, density = _extract_usda_portions(obj)
        portions_total += len(portions)
        cat_obj = obj.get("foodCategory")
        category = str(cat_obj.get("description") if isinstance(cat_obj, dict) else (cat_obj or "")).strip()

        # Generate a concise culinary alias by flipping "Oil, olive, ..." -> "olive oil" when obvious
        aliases: list[str] = []
        parts = [pt.strip() for pt in desc.split(",") if pt.strip()]
        if len(parts) >= 2:
            aliases.append(f"{parts[1]} {parts[0]}".lower())
        records.append(
            FoodRecord(
                id=rec_id,
                name=desc,
                source=source_label,
                per_100g=per_100g,
                aliases=tuple(aliases),
                density_g_per_ml=density,
                portions=portions,
                source_id=fdc_id,
                category=category,
            )
        )

    conn = init_nutrition_db(db_path)
    try:
        imported = upsert_foods(
            conn,
            records,
            source_meta={"last_usda_source": source_label, "last_usda_file": src.name},
        )
    finally:
        conn.close()
    return {
        "imported": imported,
        "skipped_incomplete": skipped_incomplete,
        "portions": portions_total,
        "db_path": str(Path(db_path)),
        "source": source_label,
    }


_BLS_HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "code": ("sbls", "bls", "bls-code", "bls code", "code", "id"),
    "name": (
        "st",
        "lebensmittelbezeichnung",
        "bezeichnung",
        "name",
        "food name",
        "description",
        "titel",
    ),
    "calories": ("enercc", "energie (kcal)", "energy (kcal)", "energie kcal", "kcal", "calories"),
    "proteinContent": ("prot", "eiweiss", "eiweiß", "protein", "proteins", "protein (g)"),
    "carbohydrateContent": ("cho", "kohlenhydrate", "carbohydrates", "carbs", "kohlenhydrate (g)"),
    "fatContent": ("fat", "fett", "total fat", "fett (g)"),
    "saturatedFatContent": ("fasat", "gesaettigte fettsaeuren", "gesättigte fettsäuren", "saturated fat"),
    "fiberContent": ("fibt", "ballaststoffe", "fiber", "fibre", "ballaststoffe (g)"),
    "sugarContent": ("sugar", "zucker", "sugars", "zucker (g)"),
    "sodiumContent": ("na", "natrium", "sodium", "natrium (mg)", "sodium (mg)"),
    "cholesterolContent": ("chol", "cholesterin", "cholesterol", "cholesterin (mg)"),
}


def _match_bls_columns(headers: list[str]) -> dict[str, int]:
    mapping: dict[str, int] = {}
    norm_headers = [re.sub(r"\s+", " ", str(h or "").strip().lower()) for h in headers]
    for field_key, candidates in _BLS_HEADER_ALIASES.items():
        for idx, h in enumerate(norm_headers):
            if h in candidates:
                mapping[field_key] = idx
                break
        if field_key in mapping:
            continue
        for idx, h in enumerate(norm_headers):
            for cand in candidates:
                if len(cand) >= 4 and cand in h:
                    mapping[field_key] = idx
                    break
            if field_key in mapping:
                break
    return mapping


def _read_tabular_rows(path: Path) -> list[list[str]]:
    suffix = path.suffix.lower()
    if suffix in (".xlsx", ".xlsm"):
        try:
            import openpyxl
        except ImportError as exc:
            raise ImportError(
                f"Importing Excel BLS file {path} requires openpyxl (`pip install openpyxl`)."
            ) from exc
        wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
        try:
            ws = wb.active
            return [
                ["" if cell is None else str(cell) for cell in row]
                for row in ws.iter_rows(values_only=True)
            ]
        finally:
            wb.close()

    raw_bytes = path.read_bytes()
    text = ""
    for enc in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            text = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    sample = text[:4096]
    if suffix == ".tsv":
        delim = "\t"
    else:
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=";,\t")
            delim = dialect.delimiter
        except csv.Error:
            delim = ";" if sample.count(";") >= sample.count(",") else ","
    reader = csv.reader(io.StringIO(text), delimiter=delim)
    return [list(row) for row in reader]


def import_bls_file(
    source_path: Path | str,
    db_path: Path | str,
    *,
    source_label: str = "BLS 4.0 (MRI, CC BY 4.0)",
) -> dict[str, Any]:
    """Import a BLS 4.0 CSV, TSV, or Excel file into SQLite."""
    src = Path(source_path)
    if not src.is_file():
        raise FileNotFoundError(f"BLS file not found: {src}")
    rows = _read_tabular_rows(src)
    if len(rows) < 2:
        raise ValueError(f"BLS file {src} contains no data rows.")
    col_map = _match_bls_columns(rows[0])
    if "name" not in col_map:
        raise ValueError(f"Could not detect food name column in BLS file {src}; headers={rows[0][:12]}")

    records: list[FoodRecord] = []
    for row in rows[1:]:
        if not row:
            continue
        name_idx = col_map["name"]
        if name_idx >= len(row):
            continue
        name = str(row[name_idx] or "").strip()
        if not name:
            continue
        code = ""
        if "code" in col_map and col_map["code"] < len(row):
            code = str(row[col_map["code"]] or "").strip()
        rec_id = f"bls-{code}" if code else f"bls-{_slugify(name)}"
        per_100g: dict[str, float] = {}
        for sk in NUTRIENT_META:
            idx = col_map.get(sk)
            if idx is None or idx >= len(row):
                continue
            val = _parse_float_loose(row[idx])
            if val is not None and val >= 0:
                per_100g[sk] = round(val, 4)
        if not per_100g:
            continue
        records.append(
            FoodRecord(
                id=rec_id,
                name=name,
                source=source_label,
                per_100g=per_100g,
                source_id=code,
            )
        )

    conn = init_nutrition_db(db_path)
    try:
        imported = upsert_foods(
            conn,
            records,
            source_meta={"last_bls_source": source_label, "last_bls_file": src.name},
        )
    finally:
        conn.close()
    return {"imported": imported, "db_path": str(Path(db_path)), "source": source_label}


def import_custom_file(source_path: Path | str, db_path: Path | str) -> dict[str, Any]:
    """Import a custom JSON, YAML, or CSV ingredient table into SQLite."""
    src = Path(source_path)
    if not src.is_file():
        raise FileNotFoundError(f"Custom ingredient file not found: {src}")
    suffix = src.suffix.lower()
    records: list[FoodRecord] = []
    source_label = f"Custom ({src.name})"
    if suffix in (".csv", ".tsv"):
        res = import_bls_file(src, db_path, source_label=source_label)
        return res
    raw = _load_structured_file(src)
    if isinstance(raw, dict):
        source_label = str(raw.get("source") or source_label)
        ing_data = raw.get("ingredients")
        if isinstance(ing_data, list):
            records = [_record_from_dict(it, default_source=source_label) for it in ing_data if isinstance(it, dict)]
        elif isinstance(ing_data, dict):
            records = [
                _record_from_dict(v, default_source=source_label, fallback_id=str(k))
                for k, v in ing_data.items()
                if isinstance(v, dict)
            ]
    elif isinstance(raw, list):
        records = [_record_from_dict(it, default_source=source_label) for it in raw if isinstance(it, dict)]

    conn = init_nutrition_db(db_path)
    try:
        imported = upsert_foods(conn, records, source_meta={"last_custom_file": src.name})
    finally:
        conn.close()
    return {"imported": imported, "db_path": str(Path(db_path)), "source": source_label}


# ---------------------------------------------------------------------------
# Open Food Facts Helper (optional authoring-time lookup)
# ---------------------------------------------------------------------------
def parse_openfoodfacts_product(prod: dict[str, Any]) -> FoodRecord | None:
    """Normalize a single Open Food Facts product payload into a ``FoodRecord``."""
    if not isinstance(prod, dict):
        return None
    code = str(prod.get("code") or "").strip()
    name = str(prod.get("product_name") or prod.get("product_name_en") or "").strip()
    brands = str(prod.get("brands") or "").strip()
    if isinstance(prod.get("brands"), list):
        brands = ", ".join(str(b) for b in prod["brands"] if b)
    if not name:
        return None
    display_name = f"{name} ({brands})" if brands and brands.lower() not in name.lower() else name
    nutr = prod.get("nutriments") if isinstance(prod.get("nutriments"), dict) else {}

    per_100g: dict[str, float] = {}
    kcal = _parse_float_loose(nutr.get("energy-kcal_100g"))
    if kcal is None:
        kj = _parse_float_loose(nutr.get("energy-kj_100g"))
        if kj is None:
            kj = _parse_float_loose(nutr.get("energy_100g"))
        if kj is not None:
            kcal = kj / 4.184
    if kcal is not None and kcal >= 0:
        per_100g["calories"] = round(kcal, 2)

    mapping = (
        ("proteinContent", "proteins_100g", 1.0),
        ("carbohydrateContent", "carbohydrates_100g", 1.0),
        ("fatContent", "fat_100g", 1.0),
        ("saturatedFatContent", "saturated-fat_100g", 1.0),
        ("fiberContent", "fiber_100g", 1.0),
        ("sugarContent", "sugars_100g", 1.0),
    )
    for sk, off_k, mult in mapping:
        val = _parse_float_loose(nutr.get(off_k))
        if val is not None and val >= 0:
            per_100g[sk] = round(val * mult, 4)

    sod = _parse_float_loose(nutr.get("sodium_100g"))
    if sod is not None and sod >= 0:
        per_100g["sodiumContent"] = round(sod * 1000.0, 2)
    else:
        salt = _parse_float_loose(nutr.get("salt_100g"))
        if salt is not None and salt >= 0:
            per_100g["sodiumContent"] = round(salt * 400.0, 2)

    if not per_100g:
        return None
    portions: dict[str, float] = {}
    sq = _parse_float_loose(prod.get("serving_quantity"))
    if sq is not None and sq > 0:
        portions["serving"] = round(sq, 2)
    return FoodRecord(
        id=f"off-{code}" if code else f"off-{_slugify(display_name)}",
        name=display_name,
        source="Open Food Facts (ODbL)",
        per_100g=per_100g,
        aliases=(name,),
        portions=portions,
        source_id=code,
    )


def lookup_openfoodfacts(
    query: str = "",
    *,
    barcode: str = "",
    limit: int = 5,
    timeout: int = 15,
) -> list[FoodRecord]:
    """Query Open Food Facts by barcode or search query (authoring-time helper)."""
    if barcode:
        bc = urllib.parse.quote(str(barcode).strip())
        url = (
            f"https://world.openfoodfacts.org/api/v2/product/{bc}.json"
            "?fields=code,product_name,product_name_en,brands,nutriments,serving_quantity"
        )
        data = json.loads(_http_get_bytes(url, timeout=timeout).decode("utf-8"))
        rec = parse_openfoodfacts_product(data.get("product") or {})
        return [rec] if rec else []

    q = urllib.parse.quote(str(query or "").strip())
    if not q:
        return []
    url = f"https://search.openfoodfacts.org/search?q={q}&page_size={max(1, int(limit))}"
    data = json.loads(_http_get_bytes(url, timeout=timeout).decode("utf-8"))
    results: list[FoodRecord] = []
    for hit in data.get("hits") or []:
        rec = parse_openfoodfacts_product(hit)
        if rec is not None:
            results.append(rec)
        if len(results) >= limit:
            break
    return results


# ---------------------------------------------------------------------------
# Layered Lookup Engine & Match Scoring
# ---------------------------------------------------------------------------
def _extract_hints_and_clean(name: str, note: str = "") -> tuple[str, dict[str, str]]:
    raw = str(name or "").strip()
    hints: dict[str, str] = {}

    low_all = f"{raw} {note or ''}".lower()
    for sz in _SIZE_TOKENS:
        if re.search(rf"\b{re.escape(sz)}\b", low_all):
            hints["size"] = sz.replace(" ", "-")
            break

    # Extract leading count-unit tokens like "balls fresh burrata" or "heads garlic"
    work = raw
    m_lead = re.match(r"^([A-Za-z]+)\s+(.+)$", work)
    if m_lead and m_lead.group(1).lower() in _LEADING_UNIT_TOKENS:
        hints["unit"] = _normalize_unit_key(m_lead.group(1))
        work = m_lead.group(2).strip()

    # Handle "1 celery stalk" / "celery stalk"
    m_trail = re.match(r"^(.+?)\s+(stalks?|cloves?|heads?|sprigs?|leaves?|slices?|wedges?|balls?)$", work, re.IGNORECASE)
    if m_trail and "unit" not in hints:
        hints.setdefault("unit", _normalize_unit_key(m_trail.group(2)))

    # Keep raw/cooked/dried state clues before stripping prep adjectives
    norm_raw = normalize_text(work)
    tokens_raw = set(norm_raw.split())
    if tokens_raw & _COOKED_CUES:
        hints["state"] = "cooked"
    elif tokens_raw & _RAW_CUES:
        hints["state"] = "raw"

    stripped = _PREP_WORDS_RE.sub(" ", work)
    stripped = re.sub(r"\([^)]*\)", lambda m: f" {m.group(0)[1:-1]} " if "%" in m.group(0) else " ", stripped)
    cleaned = normalize_text(stripped)
    if not cleaned:
        cleaned = norm_raw
    return cleaned, hints


def _score_candidate(query_norm: str, alias_norm: str, record: FoodRecord, state_hint: str) -> float:
    if not query_norm or not alias_norm:
        return 0.0
    if query_norm == alias_norm:
        score = 1.0
    else:
        q_toks = set(query_norm.split())
        a_toks = set(alias_norm.split())
        if not q_toks or not a_toks:
            return 0.0
        overlap = len(q_toks & a_toks)
        jacc = overlap / len(q_toks | a_toks)
        cover_q = overlap / len(q_toks)
        cover_a = overlap / len(a_toks)
        seq = difflib.SequenceMatcher(None, query_norm, alias_norm).ratio()
        if cover_q == 1.0:
            score = 0.84 + 0.14 * cover_a
        elif cover_a == 1.0:
            score = 0.78 + 0.14 * cover_q
        else:
            score = max(seq * 0.92, jacc * 0.95 + 0.05 * seq)
            if overlap == 0 and seq < 0.78:
                score *= 0.65

    # Prefer matching raw/cooked state when explicitly requested
    rec_toks = set(normalize_text(record.name).split()) | set(alias_norm.split())
    if state_hint == "cooked":
        if rec_toks & _COOKED_CUES:
            score += 0.08
        elif rec_toks & _RAW_CUES:
            score -= 0.18
    elif state_hint == "raw":
        if rec_toks & _RAW_CUES:
            score += 0.06
        elif rec_toks & _COOKED_CUES:
            score -= 0.18
    return max(0.0, min(1.08, score))


class NutritionLookupEngine:
    """Layered offline nutrition resolver (Pantry > SQLite DB > Bundled Base DB)."""

    def __init__(
        self,
        *,
        db_path: Path | str | None = None,
        pantry_path: Path | str | None = None,
        use_bundled: bool = True,
    ) -> None:
        self.db_path = Path(db_path) if db_path else None
        self.pantry_path = Path(pantry_path) if pantry_path else None
        self.use_bundled = use_bundled

        self._pantry_foods: list[FoodRecord] = []
        self._pantry_by_id: dict[str, FoodRecord] = {}
        self._pantry_aliases: dict[str, str] = {}
        self._pantry_skip: set[str] = set()
        if self.pantry_path and self.pantry_path.is_file():
            pf, pa, ps = load_pantry_file(self.pantry_path)
            self._pantry_foods = pf
            self._pantry_by_id = {r.id: r for r in pf}
            self._pantry_aliases = pa
            self._pantry_skip = ps

        self._bundled_foods: list[FoodRecord] = load_bundled_ingredients() if use_bundled else []
        self._bundled_by_id: dict[str, FoodRecord] = {r.id: r for r in self._bundled_foods}

        self._db_exists = bool(self.db_path and self.db_path.is_file())

    def db_info(self) -> dict[str, Any]:
        sqlite_count = 0
        sqlite_sources: list[str] = []
        if self._db_exists and self.db_path is not None:
            conn = sqlite3.connect(str(self.db_path))
            try:
                cur = conn.execute("SELECT COUNT(*) FROM foods")
                sqlite_count = int(cur.fetchone()[0])
                cur = conn.execute("SELECT DISTINCT source FROM foods ORDER BY source")
                sqlite_sources = [str(r[0]) for r in cur.fetchall()]
            except sqlite3.Error:
                pass
            finally:
                conn.close()
        return {
            "bundled_count": len(self._bundled_foods),
            "bundled_path": str(BUNDLED_BASE_DB_PATH),
            "bundled_source": BUNDLED_SOURCE_LABEL,
            "sqlite_path": str(self.db_path) if self.db_path else "",
            "sqlite_exists": self._db_exists,
            "sqlite_count": sqlite_count,
            "sqlite_sources": sqlite_sources,
            "pantry_path": str(self.pantry_path) if self.pantry_path else "",
            "pantry_exists": bool(self.pantry_path and self.pantry_path.is_file()),
            "pantry_count": len(self._pantry_foods),
            "pantry_aliases": len(self._pantry_aliases),
            "pantry_skip": len(self._pantry_skip),
        }

    def _row_to_record(self, row: sqlite3.Row) -> FoodRecord:
        return FoodRecord(
            id=str(row["id"]),
            name=str(row["name"]),
            source=str(row["source"]),
            per_100g=json.loads(row["per_100g_json"]),
            aliases=(),
            density_g_per_ml=row["density_g_per_ml"],
            portions=json.loads(row["portions_json"]),
            cooked_yield_factor=float(row["cooked_yield_factor"] or 1.0),
            source_id=str(row["source_id"] or ""),
            category=str(row["category"] or ""),
            skip=bool(row["skip"]),
        )

    def _get_by_id(self, food_id: str) -> FoodRecord | None:
        if food_id in self._pantry_by_id:
            return self._pantry_by_id[food_id]
        if self._db_exists and self.db_path is not None:
            conn = sqlite3.connect(str(self.db_path))
            conn.row_factory = sqlite3.Row
            try:
                row = conn.execute("SELECT * FROM foods WHERE id = ?", (food_id,)).fetchone()
                if row is not None:
                    return self._row_to_record(row)
            finally:
                conn.close()
        return self._bundled_by_id.get(food_id)

    def _sqlite_candidates(self, query_norm: str, *, limit: int = 40) -> list[tuple[FoodRecord, str]]:
        if not self._db_exists or self.db_path is None or not query_norm:
            return []
        tokens = [t for t in query_norm.split() if len(t) >= 2]
        if not tokens:
            return []
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        out: list[tuple[FoodRecord, str]] = []
        try:
            # 1) Exact alias hits
            rows = conn.execute(
                """
                SELECT f.*, a.norm_alias AS matched_alias
                FROM aliases a JOIN foods f ON f.id = a.food_id
                WHERE a.norm_alias = ?
                LIMIT ?
                """,
                (query_norm, limit),
            ).fetchall()
            for r in rows:
                out.append((self._row_to_record(r), str(r["matched_alias"])))
            if len(out) < limit:
                # 2) Token LIKE search favoring longest token
                lead = max(tokens, key=len)
                rows = conn.execute(
                    """
                    SELECT DISTINCT f.*, f.norm_name AS matched_alias
                    FROM foods f LEFT JOIN aliases a ON a.food_id = f.id
                    WHERE f.norm_name LIKE ? OR a.norm_alias LIKE ?
                    LIMIT ?
                    """,
                    (f"%{lead}%", f"%{lead}%", limit * 2),
                ).fetchall()
                seen = {rec.id for rec, _ in out}
                for r in rows:
                    if str(r["id"]) not in seen:
                        seen.add(str(r["id"]))
                        out.append((self._row_to_record(r), str(r["matched_alias"])))
        finally:
            conn.close()
        return out

    def _score_layer(
        self,
        records: list[FoodRecord],
        query_norm: str,
        state_hint: str,
        *,
        priority_bonus: float = 0.0,
    ) -> list[tuple[FoodRecord, float]]:
        scored: dict[str, tuple[FoodRecord, float]] = {}
        for rec in records:
            best = 0.0
            for cand in (rec.name, rec.id.replace("-", " "), *rec.aliases):
                s = _score_candidate(query_norm, normalize_text(cand), rec, state_hint)
                if s > best:
                    best = s
            if best > 0.0:
                scored[rec.id] = (rec, best + priority_bonus)
        return sorted(scored.values(), key=lambda pair: (-pair[1], len(pair[0].name)))

    def search(self, query: str, *, limit: int = 5) -> list[tuple[FoodRecord, float]]:
        """Search across Pantry, SQLite DB, and Bundled Base DB."""
        cleaned, hints = _extract_hints_and_clean(query)
        q_norm = normalize_text(query)
        state = hints.get("state", "")
        best_by_id: dict[str, tuple[FoodRecord, float]] = {}

        def _add(pairs: list[tuple[FoodRecord, float]]) -> None:
            for rec, sc in pairs:
                prev = best_by_id.get(rec.id)
                if prev is None or sc > prev[1]:
                    best_by_id[rec.id] = (rec, min(1.0, sc))

        if self._pantry_foods:
            _add(self._score_layer(self._pantry_foods, cleaned, state, priority_bonus=0.06))
            if q_norm != cleaned:
                _add(self._score_layer(self._pantry_foods, q_norm, state, priority_bonus=0.06))
        if self._db_exists:
            sq_pairs: list[tuple[FoodRecord, float]] = []
            for q_try in ({cleaned, q_norm}):
                for rec, m_alias in self._sqlite_candidates(q_try):
                    sc = max(
                        _score_candidate(q_try, m_alias, rec, state),
                        _score_candidate(q_try, normalize_text(rec.name), rec, state),
                    )
                    if sc > 0:
                        sq_pairs.append((rec, sc + 0.02))
            _add(sq_pairs)
        if self._bundled_foods:
            _add(self._score_layer(self._bundled_foods, cleaned, state, priority_bonus=0.0))
            if q_norm != cleaned:
                _add(self._score_layer(self._bundled_foods, q_norm, state, priority_bonus=0.0))

        ranked = sorted(best_by_id.values(), key=lambda p: (-p[1], len(p[0].name)))
        return ranked[: max(1, int(limit))]

    def match_ingredient(self, name: str, note: str = "") -> tuple[FoodRecord | None, float, dict[str, str]]:
        """Match an ingredient name (and optional prep note) against layered sources."""
        raw_norm = normalize_text(name)
        cleaned, hints = _extract_hints_and_clean(name, note)
        state = hints.get("state", "")

        # Pantry skip list
        if raw_norm in self._pantry_skip or cleaned in self._pantry_skip:
            return None, 0.0, {**hints, "skip": "true"}

        # Pantry explicit alias redirect
        for key in (raw_norm, cleaned):
            target_id = self._pantry_aliases.get(key)
            if target_id:
                rec = self._get_by_id(target_id)
                if rec is not None:
                    return rec, 1.0, {**hints, "via_alias": key}

        # Build candidate queries (handle "A or B" alternatives cleanly)
        queries: list[str] = [raw_norm]
        if cleaned and cleaned != raw_norm:
            queries.append(cleaned)
        if " or " in cleaned:
            parts = [p.strip() for p in cleaned.split(" or ") if p.strip()]
            if parts:
                # Try first alternative + suffix if last token looks shared ("chicken or vegetable stock")
                tail_words = parts[-1].split()
                if len(tail_words) >= 2 and len(parts[0].split()) == 1:
                    queries.append(f"{parts[0]} {' '.join(tail_words[1:])}")
                queries.extend(parts)

        best_rec: FoodRecord | None = None
        best_score = 0.0

        # Priority 1: Pantry entries
        if self._pantry_foods:
            for q in queries:
                hits = self._score_layer(self._pantry_foods, q, state, priority_bonus=0.05)
                if hits and hits[0][1] >= 0.72 and hits[0][1] > best_score:
                    best_rec, best_score = hits[0]
            if best_rec is not None and best_score >= 0.90:
                return best_rec, min(1.0, best_score), hints

        # Priority 2: External SQLite DB
        if self._db_exists:
            for q in queries:
                for rec, m_alias in self._sqlite_candidates(q, limit=30):
                    sc = max(
                        _score_candidate(q, m_alias, rec, state),
                        _score_candidate(q, normalize_text(rec.name), rec, state),
                    )
                    if sc >= 0.72 and (sc + 0.01) > best_score:
                        best_rec, best_score = rec, sc + 0.01
            if best_rec is not None and best_score >= 0.92:
                return best_rec, min(1.0, best_score), hints

        # Priority 3: Bundled Base DB
        if self._bundled_foods:
            for q in queries:
                hits = self._score_layer(self._bundled_foods, q, state, priority_bonus=0.0)
                if hits and hits[0][1] >= 0.70 and hits[0][1] > best_score:
                    best_rec, best_score = hits[0]

        if best_rec is None or best_score < 0.70:
            return None, 0.0, hints
        return best_rec, min(1.0, best_score), hints

    def resolve_ingredient_grams(
        self,
        ing: dict[str, Any],
        food: FoodRecord,
        hints: dict[str, str],
    ) -> tuple[float | None, str]:
        """Convert an ingredient dict's parsed quantity into grams using *food* metadata."""
        qty = ing.get("quantity") or {}
        raw_val = qty.get("value")
        if raw_val is None:
            return None, "non_scalable"
        val = float(raw_val)
        if val <= 0:
            return None, "non_scalable"
        unit = str(qty.get("unit") or "").strip()
        dim = qty.get("dimension")

        if dim == "mass" and unit:
            try:
                return convert_unit(val, unit, "g"), "mass"
            except ValueError:
                return None, "unconvertible_unit"

        if dim == "volume" and unit:
            u_key = _normalize_unit_key(unit)
            if u_key == "el":
                u_key = "tbsp"
            elif u_key == "tl":
                u_key = "tsp"
            if u_key in food.portions:
                return val * float(food.portions[u_key]), "portion"
            try:
                ml = convert_unit(val, unit, "ml")
            except ValueError:
                return None, "unconvertible_unit"
            if food.density_g_per_ml and food.density_g_per_ml > 0:
                return ml * float(food.density_g_per_ml), "density"
            return ml, "water_density_fallback"

        # Count or unitless quantity ("1 large egg", "2 balls fresh burrata", "3 cloves garlic")
        candidates: list[str] = []
        if unit:
            candidates.append(_normalize_unit_key(unit))
            candidates.append(_singularize_word(unit))
        if hints.get("unit"):
            candidates.append(_normalize_unit_key(hints["unit"]))
        if hints.get("size"):
            candidates.append(_normalize_unit_key(hints["size"]))
        candidates.extend(["unit", "medium", "whole", "piece"])
        for cand in candidates:
            if cand and cand in food.portions:
                return val * float(food.portions[cand]), "portion"
        return None, "unconvertible_unit"


def _build_nutrition_source_label(sources: list[str]) -> str:
    unique: list[str] = []
    for s in sources:
        clean = str(s or "").strip()
        if clean and clean not in unique:
            unique.append(clean)
    if not unique:
        return BUNDLED_SOURCE_LABEL
    return " + ".join(unique)


def compute_recipe_nutrition_from_ingredients(
    ingredients: list[dict[str, Any]],
    *,
    base_servings: float = 4.0,
    yield_unit: str = "servings",
    engine: NutritionLookupEngine | None = None,
    total_weight_g: float | None = None,
    serving_weight_g: float | None = None,
    decimal_sep: str = ".",
    nutrient_fields: Iterable[str] = DEFAULT_NUTRITION_FIELDS,
) -> dict[str, Any]:
    """Compute unified recipe nutrition profile directly from structured ingredient lines."""
    eff_engine = engine if engine is not None else NutritionLookupEngine()
    fields = [k for k in nutrient_fields if k in NUTRIENT_META]
    if not fields:
        fields = list(DEFAULT_NUTRITION_FIELDS)

    totals: dict[str, float] = {k: 0.0 for k in fields}
    present_keys: set[str] = set()
    sum_grams = 0.0
    matched_count = 0
    scalable_count = 0
    qualitative_count = 0
    skipped_count = 0
    unmatched_names: list[str] = []
    sources_used: list[str] = []
    breakdown: list[dict[str, Any]] = []

    for idx, ing in enumerate(ingredients):
        name = str(ing.get("name") or "").strip()
        note = str(ing.get("note") or "").strip()
        amount_raw = str(ing.get("amount_raw") or "").strip()
        qty = ing.get("quantity") or {}
        is_scalable = bool(ing.get("scalable") and qty.get("value") is not None)

        if is_non_consumed_medium(name, note):
            skipped_count += 1
            breakdown.append(
                {
                    "index": idx,
                    "name": name,
                    "amount_raw": amount_raw,
                    "status": "skipped_medium",
                    "food_id": "",
                    "food_name": "",
                    "source": "",
                    "score": 0.0,
                    "grams": 0.0,
                    "weight_reason": "drained_cooking_medium",
                    "per_100g": {},
                    "nutrients": {},
                    "included": False,
                }
            )
            continue

        if not is_scalable:
            qualitative_count += 1
            breakdown.append(
                {
                    "index": idx,
                    "name": name,
                    "amount_raw": amount_raw,
                    "status": "qualitative",
                    "food_id": "",
                    "food_name": "",
                    "source": "",
                    "score": 0.0,
                    "grams": 0.0,
                    "weight_reason": "non_scalable",
                    "per_100g": {},
                    "nutrients": {},
                    "included": False,
                }
            )
            continue

        scalable_count += 1
        food, score, hints = eff_engine.match_ingredient(name, note)
        if hints.get("skip") == "true":
            skipped_count += 1
            scalable_count -= 1
            breakdown.append(
                {
                    "index": idx,
                    "name": name,
                    "amount_raw": amount_raw,
                    "status": "skipped_pantry",
                    "food_id": "",
                    "food_name": "",
                    "source": "Project Pantry",
                    "score": 1.0,
                    "grams": 0.0,
                    "weight_reason": "pantry_skip",
                    "per_100g": {},
                    "nutrients": {},
                    "included": False,
                }
            )
            continue

        if food is None:
            unmatched_names.append(name or amount_raw)
            breakdown.append(
                {
                    "index": idx,
                    "name": name,
                    "amount_raw": amount_raw,
                    "status": "unmatched",
                    "food_id": "",
                    "food_name": "",
                    "source": "",
                    "score": 0.0,
                    "grams": 0.0,
                    "weight_reason": "no_db_match",
                    "per_100g": {},
                    "nutrients": {},
                    "included": False,
                }
            )
            continue

        grams, w_reason = eff_engine.resolve_ingredient_grams(ing, food, hints)
        if grams is None or grams <= 0:
            unmatched_names.append(name or amount_raw)
            breakdown.append(
                {
                    "index": idx,
                    "name": name,
                    "amount_raw": amount_raw,
                    "status": "unmatched",
                    "food_id": food.id,
                    "food_name": food.name,
                    "source": food.source,
                    "score": round(score, 3),
                    "grams": 0.0,
                    "weight_reason": w_reason,
                    "per_100g": {},
                    "nutrients": {},
                    "included": False,
                }
            )
            continue

        matched_count += 1
        sum_grams += grams
        sources_used.append(food.source)

        factor = grams / 100.0
        item_per_100: dict[str, float] = {}
        item_nutrients: dict[str, float] = {}
        for sk in fields:
            val100 = food.per_100g.get(sk)
            if val100 is None:
                continue
            item_per_100[sk] = round(float(val100), 4)
            contrib = float(val100) * factor
            item_nutrients[sk] = round(contrib, 3)
            totals[sk] += contrib
            present_keys.add(sk)

        breakdown.append(
            {
                "index": idx,
                "name": name,
                "amount_raw": amount_raw,
                "status": "matched",
                "food_id": food.id,
                "food_name": food.name,
                "source": food.source,
                "score": round(score, 3),
                "grams": round(grams, 2),
                "weight_reason": w_reason,
                "per_100g": item_per_100,
                "nutrients": item_nutrients,
                "included": True,
            }
        )

    exp_total_g = float(total_weight_g) if (total_weight_g and total_weight_g > 0) else None
    exp_serv_g = float(serving_weight_g) if (serving_weight_g and serving_weight_g > 0) else None
    eff_total_g = exp_total_g if exp_total_g else (sum_grams if sum_grams > 0 else None)
    if exp_total_g:
        weight_source = "explicit_total"
        is_estimated = False
    elif eff_total_g:
        weight_source = "ingredients_sum"
        is_estimated = True
    else:
        weight_source = "none"
        is_estimated = True

    eff_serv_g = exp_serv_g
    if eff_serv_g is None and eff_total_g and base_servings > 0:
        eff_serv_g = eff_total_g / base_servings

    nutrients_total: list[dict[str, Any]] = []
    nutrients_per_100g: list[dict[str, Any]] = []
    nutrients_per_serving: list[dict[str, Any]] = []
    for sk in fields:
        if sk not in present_keys:
            continue
        lbl, unit = NUTRIENT_META[sk]
        vt = totals[sk]
        nutrients_total.append(
            {
                "key": sk,
                "label": lbl,
                "value": vt,
                "unit": unit,
                "formatted": format_nutrient(vt, unit, decimal_sep=decimal_sep),
            }
        )
        if eff_total_g and eff_total_g > 0:
            v100 = vt * (100.0 / eff_total_g)
            nutrients_per_100g.append(
                {
                    "key": sk,
                    "label": lbl,
                    "value": v100,
                    "unit": unit,
                    "formatted": format_nutrient(v100, unit, decimal_sep=decimal_sep),
                }
            )
        if base_servings > 0:
            vs = vt / base_servings
            nutrients_per_serving.append(
                {
                    "key": sk,
                    "label": lbl,
                    "value": vs,
                    "unit": unit,
                    "formatted": format_nutrient(vs, unit, decimal_sep=decimal_sep),
                }
            )

    yield_sing = str(yield_unit or "serving").strip()
    if yield_sing.endswith("s") and len(yield_sing) > 2:
        yield_sing = yield_sing[:-1]
    per_label = f"per {yield_sing or 'serving'}"
    source_label = _build_nutrition_source_label(sources_used)

    return {
        "mode": "ingredients",
        "basis": "total",
        "per": per_label,
        "base_servings": float(base_servings),
        "yield_unit": yield_unit,
        "total_weight_g": round(eff_total_g, 2) if eff_total_g else None,
        "serving_weight_g": round(eff_serv_g, 2) if eff_serv_g else None,
        "weight_source": weight_source,
        "is_estimated": is_estimated,
        "is_auto_calculated": True,
        "nutrition_source": source_label,
        "components": [],
        "nutrients_total": nutrients_total,
        "nutrients_per_100g": nutrients_per_100g,
        "nutrients_per_serving": nutrients_per_serving,
        "ingredient_breakdown": breakdown,
        "coverage": {
            "matched": matched_count,
            "scalable": scalable_count,
            "qualitative": qualitative_count,
            "skipped": skipped_count,
            "unmatched": len(unmatched_names),
            "unmatched_names": unmatched_names,
            "sources": sorted(set(sources_used)),
        },
        "total_weight_display": (
            f"{format_number(eff_total_g, decimal_sep=decimal_sep)} g" if eff_total_g else ""
        ),
    }


def profile_to_schema_nutrition(profile: dict[str, Any]) -> dict[str, Any]:
    """Build a ``schema.org/NutritionInformation`` dict from a computed nutrition profile."""
    from .schema_recipe import NUTRITION_LABEL_TO_SCHEMA

    out: dict[str, Any] = {"@type": "NutritionInformation"}
    serv_g = profile.get("serving_weight_g")
    per_lbl = str(profile.get("per") or "per serving")
    if serv_g:
        out["servingSize"] = f"{per_lbl} ({round(float(serv_g))} g)"
    else:
        out["servingSize"] = per_lbl
    rows = list(profile.get("nutrients_per_serving") or profile.get("nutrients_per_100g") or [])
    for item in rows:
        key = str(item.get("key") or NUTRITION_LABEL_TO_SCHEMA.get(str(item.get("label") or "").lower()) or "")
        if not key:
            continue
        formatted = str(item.get("formatted") or "").strip()
        if key == "calories":
            formatted = re.sub(r"\bkcal\b", "calories", formatted, flags=re.IGNORECASE)
        out[key] = formatted
    return out


__all__ = [
    "DEFAULT_NUTRITION_FIELDS",
    "NUTRIENT_META",
    "DEFAULT_DB_PATH",
    "BUNDLED_BASE_DB_PATH",
    "USDA_DOWNLOADS_PAGE",
    "USDA_SR_LEGACY_JSON_URL",
    "BUNDLED_SOURCE_LABEL",
    "FoodRecord",
    "normalize_text",
    "is_non_consumed_medium",
    "load_bundled_ingredients",
    "load_pantry_file",
    "save_food_to_pantry",
    "init_nutrition_db",
    "upsert_foods",
    "resolve_latest_usda_zip_url",
    "download_file",
    "import_usda_json",
    "import_bls_file",
    "import_custom_file",
    "parse_openfoodfacts_product",
    "lookup_openfoodfacts",
    "NutritionLookupEngine",
    "compute_recipe_nutrition_from_ingredients",
    "profile_to_schema_nutrition",
]
