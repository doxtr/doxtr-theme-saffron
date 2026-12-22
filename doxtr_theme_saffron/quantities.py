"""Pure Python culinary quantity parser, unit converter, and recipe scaler.

Zero Sphinx dependencies so both build-time renderers and standalone tests can
import this module directly. Semantics mirror ``doxtr-recipe-calc.js``.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

UNICODE_FRACTIONS: dict[str, float] = {
    "¼": 0.25,
    "½": 0.5,
    "¾": 0.75,
    "⅐": 1.0 / 7.0,
    "⅑": 1.0 / 9.0,
    "⅒": 0.1,
    "⅓": 1.0 / 3.0,
    "⅔": 2.0 / 3.0,
    "⅕": 0.2,
    "⅖": 0.4,
    "⅗": 0.6,
    "⅘": 0.8,
    "⅙": 1.0 / 6.0,
    "⅚": 5.0 / 6.0,
    "⅛": 0.125,
    "⅜": 0.375,
    "⅝": 0.625,
    "⅞": 0.875,
}

_UNICODE_FRAC_RE = re.compile("[" + "".join(UNICODE_FRACTIONS) + "]")

# Unit conversion factors to canonical base unit (g for mass, ml for volume)
MASS_UNITS: dict[str, tuple[float, str]] = {
    "mg": (0.001, "mg"),
    "milligram": (0.001, "mg"),
    "milligrams": (0.001, "mg"),
    "g": (1.0, "g"),
    "gram": (1.0, "g"),
    "grams": (1.0, "g"),
    "gramm": (1.0, "g"),
    "kg": (1000.0, "kg"),
    "kilogram": (1000.0, "kg"),
    "kilograms": (1000.0, "kg"),
    "kilogramm": (1000.0, "kg"),
    "oz": (28.349523125, "oz"),
    "ounce": (28.349523125, "oz"),
    "ounces": (28.349523125, "oz"),
    "lb": (453.59237, "lb"),
    "lbs": (453.59237, "lb"),
    "pound": (453.59237, "lb"),
    "pounds": (453.59237, "lb"),
}

# Volume units mapped to ml (case-sensitive check happens for EL/TL/L before lower)
VOLUME_UNITS: dict[str, tuple[float, str]] = {
    "ml": (1.0, "ml"),
    "milliliter": (1.0, "ml"),
    "milliliters": (1.0, "ml"),
    "millilitre": (1.0, "ml"),
    "cl": (10.0, "cl"),
    "dl": (100.0, "dl"),
    "l": (1000.0, "l"),
    "liter": (1000.0, "l"),
    "liters": (1000.0, "l"),
    "litre": (1000.0, "l"),
    "litres": (1000.0, "l"),
    "tsp": (4.92892159375, "tsp"),
    "teaspoon": (4.92892159375, "tsp"),
    "teaspoons": (4.92892159375, "tsp"),
    "tl": (5.0, "TL"),
    "tbsp": (14.78676478125, "tbsp"),
    "tablespoon": (14.78676478125, "tbsp"),
    "tablespoons": (14.78676478125, "tbsp"),
    "el": (15.0, "EL"),
    "fl oz": (29.5735295625, "fl oz"),
    "floz": (29.5735295625, "fl oz"),
    "cup": (236.5882365, "cup"),
    "cups": (236.5882365, "cup"),
    "pt": (473.176473, "pt"),
    "pint": (473.176473, "pt"),
    "pints": (473.176473, "pt"),
    "qt": (946.352946, "qt"),
    "quart": (946.352946, "qt"),
    "quarts": (946.352946, "qt"),
}

_COUNT_UNITS: set[str] = {
    "clove", "cloves", "zehe", "zehen",
    "slice", "slices", "scheibe", "scheiben",
    "piece", "pieces", "stück", "stueck", "stk",
    "sprig", "sprigs", "zweig", "zweige",
    "bunch", "bunches", "bund",
    "can", "cans", "dose", "dosen",
    "jar", "jars", "glas",
    "pack", "packs", "packet", "packets", "packung", "päckchen",
    "leaf", "leaves", "blatt", "blätter",
    "stalk", "stalks", "stange", "stangen",
    "head", "heads", "kopf",
    "egg", "eggs", "ei", "eier",
    "loaf", "loaves", "laib",
    "sheet", "sheets",
    "strip", "strips",
    "cube", "cubes",
    "pod", "pods",
    "strip", "strips",
    "strand", "strands", "faden", "fäden",
}

_NON_SCALABLE_PATTERNS = re.compile(
    r"^(?:to\s+taste|nach\s+geschmack|as\s+needed|nach\s+bedarf|optional|"
    r"for\s+dusting|zum\s+bestäuben|for\s+serving|zum\s+servieren|"
    r"for\s+frying|for\s+greasing|pinch|a\s+pinch|prise|ein\s+wenig|"
    r"dash|a\s+dash|splash|a\s+splash|drizzle|handful|a\s+handful|"
    r"some|etwas|qb|q\.b\.|tt|—|-)$",
    re.IGNORECASE,
)

# Single-number pattern matching unicode frac, mixed frac, slash frac, decimal (, or .), or int
_NUM_ATOM = (
    r"(?:\d+\s+\d+\s*/\s*\d+"
    r"|\d+\s*[" + "".join(UNICODE_FRACTIONS) + r"]"
    r"|\d+\s*/\s*\d+"
    r"|[" + "".join(UNICODE_FRACTIONS) + r"]"
    r"|\d+[.,]\d+"
    r"|\d+)"
)

_QTY_PREFIX_RE = re.compile(
    rf"^\s*(?P<lo>{_NUM_ATOM})"
    rf"(?:\s*(?:[-–—]|to|bis)\s*(?P<hi>{_NUM_ATOM}))?"
    rf"(?:\s*(?P<unit>fl\.?\s*oz\.?|milligrams?|kilograms?|gramms?|grams?|milliliters?|millilitres?|"
    rf"liters?|litres?|teaspoons?|tablespoons?|ounces?|pounds?|pints?|quarts?|cups?|"
    rf"tbsp\.?|tsp\.?|floz|kcal|mg|kg|lb|lbs|oz|ml|cl|dl|pt|qt|EL|TL|g|l|L))?(?P<rest>.*)$",
    re.IGNORECASE,
)

_UNIT_EXACT_PREFIX_RE = re.compile(
    r"^(?:fl\.?\s*oz\.?|milligrams?|kilograms?|kilogramm|gramms?|grams?|milliliters?|millilitres?|"
    r"liters?|litres?|teaspoons?|tablespoons?|ounces?|pounds?|pints?|quarts?|cups?|"
    r"tbsp\.?|tsp\.?|floz|mg|kg|lbs|lb|oz|ml|cl|dl|pt|qt|EL|TL|g|l|L)(?:\b|(?=\s|$|[.,;:)]))",
    re.IGNORECASE,
)

_GROUP_HEADER_RE = re.compile(r"^(?:\[\s*(.+?)\s*\]|-{2,}\s*(.+?)\s*-{2,}|==\s*(.+?)\s*==)$")


@dataclass(frozen=True)
class ParsedQuantity:
    """Structured numeric representation of a culinary amount."""

    value: float | None = None
    max_value: float | None = None
    unit: str = ""
    dimension: str | None = None  # "mass" | "volume" | "count" | "temp" | None
    raw_amount: str = ""
    decimal_style: str = "."
    scalable: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "value": self.value,
            "max_value": self.max_value,
            "unit": self.unit,
            "dimension": self.dimension,
            "raw_amount": self.raw_amount,
            "decimal_style": self.decimal_style,
            "scalable": self.scalable,
        }


@dataclass(frozen=True)
class ParsedIngredient:
    """Structured ingredient row inside an ``.. ingredients::`` block."""

    amount_raw: str
    quantity: ParsedQuantity
    name: str
    note: str = ""
    group: str = ""
    scalable: bool = False
    index: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "amount_raw": self.amount_raw,
            "quantity": self.quantity.to_dict(),
            "name": self.name,
            "note": self.note,
            "group": self.group,
            "scalable": self.scalable,
        }


def canonical_unit(unit: str) -> tuple[str, str | None]:
    """Return ``(canonical_unit, dimension)`` for a raw unit string."""
    u = unit.strip().rstrip(".")
    if not u:
        return "", None
    low = re.sub(r"\s+", " ", u.lower())
    if low == "fl. oz":
        low = "fl oz"
    if low in MASS_UNITS:
        return MASS_UNITS[low][1], "mass"
    if low in VOLUME_UNITS:
        return VOLUME_UNITS[low][1], "volume"
    if low in _COUNT_UNITS:
        return u, "count"
    return u, None


def _detect_decimal_style(text: str) -> str:
    if "," in text and "." not in text:
        return ","
    return "."


def parse_number(text: str) -> tuple[float | None, float | None, str]:
    """Parse a single number or range string into ``(value, max_value, decimal_style)``.

    Supports integers, dot decimals, European comma decimals, slash fractions,
    mixed fractions, unicode vulgar fractions, and ranges (``2-3``, ``2–3``).
    """
    raw = str(text or "").strip()
    if not raw:
        return None, None, "."

    dec_style = _detect_decimal_style(raw)

    def _parse_single(atom: str) -> float | None:
        s = atom.strip()
        if not s:
            return None
        # Mixed unicode fraction: e.g. "1½" or "1 ½"
        m = re.fullmatch(r"(\d+)\s*([" + "".join(UNICODE_FRACTIONS) + r"])", s)
        if m:
            return float(int(m.group(1))) + UNICODE_FRACTIONS[m.group(2)]
        # Standalone unicode fraction
        if len(s) == 1 and s in UNICODE_FRACTIONS:
            return UNICODE_FRACTIONS[s]
        # Mixed slash fraction: e.g. "1 1/2"
        m = re.fullmatch(r"(\d+)\s+(\d+)\s*/\s*(\d+)", s)
        if m:
            den = int(m.group(3))
            if den == 0:
                return None
            return float(int(m.group(1))) + int(m.group(2)) / den
        # Simple slash fraction: e.g. "3/4"
        m = re.fullmatch(r"(\d+)\s*/\s*(\d+)", s)
        if m:
            den = int(m.group(2))
            if den == 0:
                return None
            return int(m.group(1)) / den
        # Decimal or integer (normalize comma to dot)
        norm = s.replace(",", ".")
        if re.fullmatch(r"\d+(?:\.\d+)?", norm):
            return float(norm)
        return None

    # Check for range separator between two atoms
    range_match = re.fullmatch(
        rf"({_NUM_ATOM})\s*(?:[-–—]|to|bis)\s*({_NUM_ATOM})",
        raw,
        re.IGNORECASE,
    )
    if range_match:
        lo = _parse_single(range_match.group(1))
        hi = _parse_single(range_match.group(2))
        if lo is not None and hi is not None:
            return lo, hi, dec_style

    val = _parse_single(raw)
    return val, None, dec_style


def parse_quantity(text: str) -> ParsedQuantity:
    """Parse an amount string such as ``1,5 kg``, ``500g``, ``2–3 tbsp``, or ``to taste``."""
    raw = str(text or "").strip()
    if not raw or _NON_SCALABLE_PATTERNS.match(raw):
        return ParsedQuantity(raw_amount=raw, scalable=False)

    m = _QTY_PREFIX_RE.match(raw)
    if not m:
        return ParsedQuantity(raw_amount=raw, scalable=False)

    lo_str = m.group("lo")
    hi_str = m.group("hi")
    unit_raw = (m.group("unit") or "").strip()
    rest = (m.group("rest") or "").strip()

    # If there is trailing non-unit text (e.g. "2 cloves" or "1 pinch"), keep it as count/raw unit
    num_text = f"{lo_str}-{hi_str}" if hi_str else lo_str
    val, max_val, dec_style = parse_number(num_text)
    if val is None:
        return ParsedQuantity(raw_amount=raw, scalable=False)

    # Check if matched unit actually glued onto a word like "lb" in "lben"
    if unit_raw and rest and not rest.startswith(("(", ",", ";")):
        # If no space separated unit from rest, it wasn't a real unit token
        return ParsedQuantity(raw_amount=raw, scalable=False)

    if not unit_raw and rest:
        # E.g. "2 cloves" or "1 pinch" passed directly to parse_quantity
        if len(rest.split()) <= 2:
            c_unit, dim = canonical_unit(rest)
            return ParsedQuantity(
                value=val,
                max_value=max_val,
                unit=c_unit,
                dimension=dim or "count",
                raw_amount=raw,
                decimal_style=dec_style,
                scalable=val > 0,
            )
        return ParsedQuantity(raw_amount=raw, scalable=False)

    c_unit, dim = canonical_unit(unit_raw)
    if not c_unit:
        dim = "count"
    return ParsedQuantity(
        value=val,
        max_value=max_val,
        unit=c_unit,
        dimension=dim,
        raw_amount=raw,
        decimal_style=dec_style,
        scalable=val > 0,
    )


def _split_name_and_note(text: str) -> tuple[str, str]:
    """Split trailing parenthetical or comma preparation note from ingredient name."""
    cleaned = text.strip()
    if not cleaned:
        return "", ""
    # Prefer comma separation if present
    if "," in cleaned:
        name, note = cleaned.split(",", 1)
        return name.strip(), note.strip()
    m = re.match(r"^(.+?)\s*\(([^)]+)\)\s*$", cleaned)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    return cleaned, ""


def is_group_header(line: str) -> str | None:
    """Return group heading title if *line* matches ``[For the Glaze]`` or ``--- Glaze ---``."""
    stripped = str(line or "").strip()
    m = _GROUP_HEADER_RE.match(stripped)
    if not m:
        return None
    return next((g.strip() for g in m.groups() if g), None)


def parse_ingredient_line(line: str, *, group: str = "", index: int = 0) -> ParsedIngredient | None:
    """Parse either pipe-delimited (``amt | name | note``) or natural ingredient lines."""
    raw = str(line or "").strip()
    if not raw or raw.startswith("#"):
        return None

    # Pipe-delimited form (unambiguous)
    if "|" in raw:
        parts = [p.strip() for p in raw.split("|")]
        amt = parts[0] if len(parts) >= 1 else ""
        name = parts[1] if len(parts) >= 2 else ""
        note = parts[2] if len(parts) >= 3 else ""
        if not name and amt:
            # Handle "| salt" edge case
            return ParsedIngredient(
                amount_raw="",
                quantity=ParsedQuantity(raw_amount="", scalable=False),
                name=amt,
                note=note,
                group=group,
                scalable=False,
                index=index,
            )
        qty = parse_quantity(amt)
        return ParsedIngredient(
            amount_raw=amt,
            quantity=qty,
            name=name,
            note=note,
            group=group,
            scalable=qty.scalable,
            index=index,
        )

    # Natural culinary line form: "1,5 kg strong bread flour (sifted)" or "Salt, to taste"
    m = _QTY_PREFIX_RE.match(raw)
    if m:
        lo_str = m.group("lo")
        hi_str = m.group("hi")
        unit_raw = (m.group("unit") or "").strip()
        rest = (m.group("rest") or "").strip()
        # Guard against unit letter being start of a word (e.g. "2 large eggs" -> unit must NOT eat "l" from "large")
        # In _QTY_PREFIX_RE, unit regex doesn't enforce word boundary on rest, so re-check!
        after_num = raw[m.end("hi") if hi_str else m.end("lo") :]
        leading_space = len(after_num) - len(after_num.lstrip())
        after_num_stripped = after_num.lstrip()
        real_unit = ""
        remainder = after_num_stripped
        if after_num_stripped:
            um = _UNIT_EXACT_PREFIX_RE.match(after_num_stripped)
            if um:
                candidate = um.group(0).strip()
                tail = after_num_stripped[um.end() :]
                # Valid unit if followed by whitespace, punctuation, or end
                if not tail or tail[0] in " \t.,;:()":
                    # Avoid mistaking bare "l" when followed immediately by space and word? Keep "l" / "L" valid.
                    real_unit = candidate
                    remainder = tail.strip()
                elif leading_space == 0:
                    # Attached unit like "500g" must end at boundary
                    real_unit = ""
                    remainder = after_num_stripped
        amt_str = f"{lo_str}–{hi_str}" if hi_str else lo_str
        if real_unit:
            amt_raw = f"{amt_str} {real_unit}" if leading_space > 0 else f"{amt_str}{real_unit}"
        else:
            amt_raw = amt_str

        # Optional count word right after bare number (e.g. "2 cloves garlic" or "3 stalks celery")
        qty = parse_quantity(amt_raw)
        if not real_unit and remainder:
            first_word_m = re.match(r"^([^\s,;()]+)(.*)$", remainder)
            if first_word_m:
                fw = first_word_m.group(1)
                if fw.lower() in _COUNT_UNITS:
                    # Keep the unit with the amount cleanly while letting name stay readable
                    qty = ParsedQuantity(
                        value=qty.value,
                        max_value=qty.max_value,
                        unit=fw,
                        dimension="count",
                        raw_amount=f"{amt_raw} {fw}",
                        decimal_style=qty.decimal_style,
                        scalable=qty.scalable,
                    )
                    amt_raw = f"{amt_raw} {fw}"
                    remainder = first_word_m.group(2).strip()

        name, note = _split_name_and_note(remainder)
        if not name:
            name = unit_raw
        return ParsedIngredient(
            amount_raw=amt_raw,
            quantity=qty,
            name=name,
            note=note,
            group=group,
            scalable=qty.scalable,
            index=index,
        )

    # Non-scalable natural line (e.g. "Sea salt, to taste")
    name, note = _split_name_and_note(raw)
    return ParsedIngredient(
        amount_raw="",
        quantity=ParsedQuantity(raw_amount="", scalable=False),
        name=name,
        note=note,
        group=group,
        scalable=False,
        index=index,
    )


def parse_ingredients_lines(lines: list[str], *, default_group: str = "") -> list[ParsedIngredient]:
    """Parse multiple ingredient lines with inline ``[Group]`` support."""
    items: list[ParsedIngredient] = []
    group = default_group.strip()
    idx = 0
    for raw in lines:
        grp = is_group_header(raw)
        if grp is not None:
            group = grp
            continue
        parsed = parse_ingredient_line(raw, group=group, index=idx)
        if parsed is not None:
            items.append(parsed)
            idx += 1
    return items


def parse_servings(raw: str | int | float | None) -> tuple[float, str]:
    """Parse ``"2 portions"`` -> ``(2.0, "portions")``; defaults to ``(4.0, "servings")``."""
    if raw is None:
        return 4.0, "servings"
    text = str(raw).strip()
    if not text:
        return 4.0, "servings"
    m = re.match(rf"^\s*({_NUM_ATOM})\s*(.*)$", text)
    if not m:
        return 4.0, text
    val, _, _ = parse_number(m.group(1))
    if val is None or val <= 0:
        return 4.0, m.group(2).strip() or "servings"
    unit = m.group(2).strip() or "servings"
    return val, unit


def parse_duration_minutes(raw: str | int | float | None) -> int | None:
    """Parse human durations like ``1 h 30 min``, ``25 min``, ``12h``, ``45m`` into minutes."""
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return max(0, int(round(raw)))
    text = str(raw).strip().lower()
    if not text:
        return None
    if re.fullmatch(r"\d+", text):
        return int(text)
    total = 0.0
    matched = False
    for m in re.finditer(
        r"(\d+(?:[.,]\d+)?)\s*(d|days?|tage?|h|hr|hrs|hours?|std\.?|stunden?|m|min|mins|minutes?|minuten?|s|sec|secs|seconds?|sek\.?|sekunden?)",
        text,
    ):
        num = float(m.group(1).replace(",", "."))
        unit = m.group(2)
        matched = True
        if unit.startswith(("d", "tag")):
            total += num * 1440
        elif unit.startswith(("h", "std", "stund")):
            total += num * 60
        elif unit.startswith(("s", "sek")):
            total += num / 60.0
        else:
            total += num
    if not matched:
        return None
    return max(1, int(round(total))) if total > 0 else 0


def parse_duration_seconds(raw: str | None) -> int | None:
    """Parse duration into seconds (useful for ``:timer:`` pills)."""
    if raw is None:
        return None
    text = str(raw).strip().lower()
    if not text:
        return None
    total = 0.0
    matched = False
    for m in re.finditer(
        r"(\d+(?:[.,]\d+)?)\s*(d|days?|tage?|h|hr|hrs|hours?|std\.?|stunden?|m|min|mins|minutes?|minuten?|s|sec|secs|seconds?|sek\.?|sekunden?)",
        text,
    ):
        num = float(m.group(1).replace(",", "."))
        unit = m.group(2)
        matched = True
        if unit.startswith(("d", "tag")):
            total += num * 86400
        elif unit.startswith(("h", "std", "stund")):
            total += num * 3600
        elif unit.startswith(("s", "sek")):
            total += num
        else:
            total += num * 60
    if not matched:
        return None
    return max(1, int(round(total))) if total > 0 else 0


def format_iso_duration(minutes: int | None) -> str | None:
    """Format minutes as ISO 8601 duration (e.g. ``PT1H30M``) for schema.org JSON-LD."""
    if minutes is None or minutes < 0:
        return None
    hours, mins = divmod(int(minutes), 60)
    parts = ["PT"]
    if hours:
        parts.append(f"{hours}H")
    if mins or not hours:
        parts.append(f"{mins}M")
    return "".join(parts)


def parse_temperature(raw: str | None) -> dict[str, Any] | None:
    """Parse oven temperatures like ``220 °C``, ``425 °F``, or ``220 °C / 430 °F``."""
    if not raw:
        return None
    text = str(raw).strip()
    if not text:
        return None
    c_val: int | None = None
    f_val: int | None = None
    cm = re.search(r"(-?\d+(?:[.,]\d+)?)\s*°?\s*C\b", text, re.IGNORECASE)
    fm = re.search(r"(-?\d+(?:[.,]\d+)?)\s*°?\s*F\b", text, re.IGNORECASE)
    if cm:
        c_val = int(round(float(cm.group(1).replace(",", "."))))
    if fm:
        f_val = int(round(float(fm.group(1).replace(",", "."))))
    if c_val is not None and f_val is None:
        f_val = int(round(c_val * 9.0 / 5.0 + 32.0))
    elif f_val is not None and c_val is None:
        c_val = int(round((f_val - 32.0) * 5.0 / 9.0))
    if c_val is None and f_val is None:
        return None
    return {"c": c_val, "f": f_val, "raw": text}


def convert_unit(value: float, from_unit: str, to_unit: str) -> float:
    """Convert *value* between compatible mass or volume units."""
    c_from, dim_from = canonical_unit(from_unit)
    c_to, dim_to = canonical_unit(to_unit)
    if c_from == c_to:
        return value
    if dim_from is None or dim_from != dim_to:
        raise ValueError(f"Incompatible units: {from_unit!r} -> {to_unit!r}")
    if dim_from == "mass":
        base = value * MASS_UNITS[c_from.lower()][0]
        return base / MASS_UNITS[c_to.lower()][0]
    if dim_from == "volume":
        base = value * VOLUME_UNITS[c_from.lower()][0]
        return base / VOLUME_UNITS[c_to.lower()][0]
    raise ValueError(f"Cannot convert unit dimension {dim_from!r}: {from_unit!r} -> {to_unit!r}")


def format_number(value: float, *, decimal_sep: str = ".") -> str:
    """Format a scaled culinary float cleanly (no trailing zeroes, max 2 decimals)."""
    if not math.isfinite(value):
        return ""
    if abs(value) >= 100:
        rounded = round(value)
    elif abs(value) >= 10:
        rounded = round(value * 10) / 10.0
    else:
        rounded = round(value * 100) / 100.0
    if abs(rounded - round(rounded)) < 1e-9:
        out = str(int(round(rounded)))
    else:
        out = f"{rounded:.2f}".rstrip("0").rstrip(".")
    if decimal_sep == ",":
        out = out.replace(".", ",")
    return out


def format_quantity(
    value: float,
    unit: str,
    *,
    max_value: float | None = None,
    decimal_sep: str = ".",
    smart_units: bool = True,
) -> tuple[str, str]:
    """Return ``(formatted_number, display_unit)`` with optional metric unit promotion."""
    disp_val = value
    disp_max = max_value
    disp_unit = unit
    if smart_units and unit:
        c_unit, dim = canonical_unit(unit)
        if dim == "mass":
            if c_unit == "g" and disp_val >= 1000.0:
                disp_val /= 1000.0
                if disp_max is not None:
                    disp_max /= 1000.0
                disp_unit = "kg"
            elif c_unit == "kg" and 0 < disp_val < 1.0:
                disp_val *= 1000.0
                if disp_max is not None:
                    disp_max *= 1000.0
                disp_unit = "g"
        elif dim == "volume":
            if c_unit == "ml" and disp_val >= 1000.0:
                disp_val /= 1000.0
                if disp_max is not None:
                    disp_max /= 1000.0
                disp_unit = "l"
            elif c_unit == "l" and 0 < disp_val < 1.0:
                disp_val *= 1000.0
                if disp_max is not None:
                    disp_max *= 1000.0
                disp_unit = "ml"
    num_str = format_number(disp_val, decimal_sep=decimal_sep)
    if disp_max is not None:
        num_str = f"{num_str}–{format_number(disp_max, decimal_sep=decimal_sep)}"
    return num_str, disp_unit


@dataclass
class ScaledResult:
    """Reference result matching ``doxtr-recipe-calc.js`` scaling math."""

    scale_factor: float
    servings: float
    anchor_index: int | None
    ingredients: list[dict[str, Any]] = field(default_factory=list)


def scale_recipe_ingredients(
    ingredients: list[ParsedIngredient],
    base_servings: float,
    *,
    target_servings: float | None = None,
    anchor_index: int | None = None,
    target_value: float | None = None,
    target_unit: str | None = None,
    smart_units: bool = True,
    decimal_sep: str = ".",
) -> ScaledResult:
    """Scale every ingredient directly from immutable base values (zero rounding drift)."""
    factor = 1.0
    used_anchor: int | None = None

    if anchor_index is not None and target_value is not None and target_value > 0:
        anchor = next((i for i in ingredients if i.index == anchor_index), None)
        if anchor is None or not anchor.scalable or anchor.quantity.value is None:
            raise ValueError(f"Ingredient index {anchor_index} is not scalable.")
        base_val = anchor.quantity.value
        effective_target = target_value
        if target_unit and anchor.quantity.unit and canonical_unit(target_unit)[0] != canonical_unit(anchor.quantity.unit)[0]:
            effective_target = convert_unit(target_value, target_unit, anchor.quantity.unit)
        factor = effective_target / base_val
        used_anchor = anchor_index
    elif target_servings is not None and target_servings > 0 and base_servings > 0:
        factor = target_servings / base_servings

    scaled_items: list[dict[str, Any]] = []
    for ing in ingredients:
        if ing.scalable and ing.quantity.value is not None:
            s_val = ing.quantity.value * factor
            s_max = ing.quantity.max_value * factor if ing.quantity.max_value is not None else None
            num_str, disp_unit = format_quantity(
                s_val,
                ing.quantity.unit,
                max_value=s_max,
                decimal_sep=decimal_sep,
                smart_units=smart_units,
            )
            scaled_items.append(
                {
                    "index": ing.index,
                    "name": ing.name,
                    "value": s_val,
                    "max_value": s_max,
                    "formatted": num_str,
                    "unit": disp_unit,
                    "note": ing.note,
                    "group": ing.group,
                    "scalable": True,
                    "is_anchor": ing.index == used_anchor,
                }
            )
        else:
            scaled_items.append(
                {
                    "index": ing.index,
                    "name": ing.name,
                    "value": None,
                    "max_value": None,
                    "formatted": ing.amount_raw,
                    "unit": "",
                    "note": ing.note,
                    "group": ing.group,
                    "scalable": False,
                    "is_anchor": False,
                }
            )

    return ScaledResult(
        scale_factor=factor,
        servings=base_servings * factor,
        anchor_index=used_anchor,
        ingredients=scaled_items,
    )
