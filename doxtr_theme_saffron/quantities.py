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


_ISO_DURATION_RE = re.compile(
    r"^P(?:(?P<years>\d+(?:[.,]\d+)?)Y)?(?:(?P<months>\d+(?:[.,]\d+)?)M)?(?:(?P<weeks>\d+(?:[.,]\d+)?)W)?(?:(?P<days>\d+(?:[.,]\d+)?)D)?"
    r"(?:T(?:(?P<hours>\d+(?:[.,]\d+)?)H)?(?:(?P<minutes>\d+(?:[.,]\d+)?)M)?(?:(?P<seconds>\d+(?:[.,]\d+)?)S)?)?$",
    re.IGNORECASE,
)


def parse_iso_duration_minutes(raw: str | None) -> int | None:
    """Parse an ISO 8601 duration (e.g. ``PT15M``, ``PT1H15M``, ``P21D``, ``P21DT15M``) into minutes."""
    if not raw:
        return None
    text = str(raw).strip()
    if not text or not text[0] in ("P", "p") or text.upper() in ("P", "PT"):
        return None
    m = _ISO_DURATION_RE.match(text)
    if not m:
        return None
    years = float((m.group("years") or "0").replace(",", "."))
    months = float((m.group("months") or "0").replace(",", "."))
    weeks = float((m.group("weeks") or "0").replace(",", "."))
    days = float((m.group("days") or "0").replace(",", "."))
    hours = float((m.group("hours") or "0").replace(",", "."))
    mins = float((m.group("minutes") or "0").replace(",", "."))
    secs = float((m.group("seconds") or "0").replace(",", "."))
    total = (
        years * 365 * 1440
        + months * 30 * 1440
        + weeks * 7 * 1440
        + days * 1440
        + hours * 60
        + mins
        + secs / 60.0
    )
    if total <= 0:
        return 0
    return max(1, int(round(total)))


def format_human_duration(minutes: int | None) -> str:
    """Format minutes as a compact human label (e.g. ``15 min``, ``1 h 15 min``, ``21 d 15 min``)."""
    if minutes is None or minutes < 0:
        return ""
    total = int(minutes)
    days, rem_d = divmod(total, 24 * 60)
    hrs, rem = divmod(rem_d, 60)
    segs: list[str] = []
    if days:
        segs.append(f"{days} d")
    if hrs:
        segs.append(f"{hrs} h")
    if rem or not segs:
        segs.append(f"{rem} min")
    return " ".join(segs)


def parse_duration_minutes(raw: str | int | float | None) -> int | None:
    """Parse ISO 8601 (``PT1H30M``, ``P21D``) or human durations (``1 h 30 min``, ``25 min``) into minutes."""
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return max(0, int(round(raw)))
    text = str(raw).strip()
    if not text:
        return None
    if text[0] in ("P", "p"):
        iso_val = parse_iso_duration_minutes(text)
        if iso_val is not None:
            return iso_val
    low = text.lower()
    if re.fullmatch(r"\d+", low):
        return int(low)
    total = 0.0
    matched = False
    for m in re.finditer(
        r"(\d+(?:[.,]\d+)?)\s*(d|days?|tage?|jours?|giorni|giorno|d[ií]as?|ġurnata|jiem|h|hr|hrs|hours?|std\.?|stunden?|heures?|ore|ora|horas?|siegħa|sigħat|m|min\.?|mins|minutes?|minuten?|minuti|minuto|minutos?|minuta|s|sec\.?|secs|seconds?|sek\.?|sekunden?|secondes?|secondi|secondo|segundos?|sekondi|sekonda)",
        low,
    ):
        num = float(m.group(1).replace(",", "."))
        unit = m.group(2)
        matched = True
        if unit.startswith(("d", "tag", "jour", "giorn", "ġurn", "gurn", "jiem")):
            total += num * 1440
        elif unit.startswith(("h", "std", "stund", "heur", "or", "siegħ", "siegh", "sigħ", "sigh")):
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
        r"(\d+(?:[.,]\d+)?)\s*(d|days?|tage?|jours?|giorni|giorno|d[ií]as?|ġurnata|jiem|h|hr|hrs|hours?|std\.?|stunden?|heures?|ore|ora|horas?|siegħa|sigħat|m|min\.?|mins|minutes?|minuten?|minuti|minuto|minutos?|minuta|s|sec\.?|secs|seconds?|sek\.?|sekunden?|secondes?|secondi|secondo|segundos?|sekondi|sekonda)",
        text,
    ):
        num = float(m.group(1).replace(",", "."))
        unit = m.group(2)
        matched = True
        if unit.startswith(("d", "tag", "jour", "giorn", "ġurn", "gurn", "jiem")):
            total += num * 86400
        elif unit.startswith(("h", "std", "stund", "heur", "or", "siegħ", "siegh", "sigħ", "sigh")):
            total += num * 3600
        elif unit.startswith(("s", "sek")):
            total += num
        else:
            total += num * 60
    if not matched:
        return None
    return max(1, int(round(total))) if total > 0 else 0


def format_iso_duration(minutes: int | None) -> str | None:
    """Format minutes as ISO 8601 duration (e.g. ``PT1H30M``, ``P21D``, ``P21DT15M``) for schema.org."""
    if minutes is None or minutes < 0:
        return None
    total = int(minutes)
    days, rem_d = divmod(total, 24 * 60)
    hours, mins = divmod(rem_d, 60)
    parts = ["P"]
    if days:
        parts.append(f"{days}D")
    if hours or mins or not days:
        parts.append("T")
        if hours:
            parts.append(f"{hours}H")
        if mins or (not hours and not days):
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


# ---------------------------------------------------------------------------
# Mixed-Dish Nutrition Engine (per-100g & arbitrary eaten-gram portions)
# ---------------------------------------------------------------------------
def parse_nutrient_value(raw: str | int | float | None) -> tuple[float | None, str]:
    """Parse a nutrient readout such as ``'495 kcal'``, ``'4,5 g'``, or ``'620 mg'``."""
    if raw is None:
        return None, ""
    if isinstance(raw, (int, float)):
        val = float(raw)
        return (val if math.isfinite(val) else None), ""
    text = str(raw).strip()
    if not text:
        return None, ""
    m = re.match(r"^\s*(\d+(?:[.,]\d+)?)\s*(.*)$", text)
    if not m:
        return None, ""
    num = float(m.group(1).replace(",", "."))
    if not math.isfinite(num):
        return None, ""
    unit = m.group(2).strip()
    return num, unit


def parse_weight_grams(raw: str | int | float | None, *, allow_volume: bool = False) -> float | None:
    """Parse a mass string (e.g. ``'500 g'``, ``'0,875 kg'``, ``'1 lb'``) into grams.

    When *allow_volume* is True, volume units are approximated at water density (1 g/ml).
    """
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        return val if math.isfinite(val) and val > 0 else None
    text = str(raw).strip()
    if not text:
        return None
    qty = parse_quantity(text)
    if not qty.scalable or qty.value is None or qty.value <= 0:
        return None
    if qty.dimension == "mass":
        try:
            return convert_unit(qty.value, qty.unit, "g")
        except ValueError:
            return None
    if allow_volume and qty.dimension == "volume":
        try:
            return convert_unit(qty.value, qty.unit, "ml")
        except ValueError:
            return None
    return None


def _format_nutrient_number(value: float, unit: str, *, decimal_sep: str = ".") -> str:
    if not math.isfinite(value):
        return ""
    if unit.lower() in {"kcal", "cal", "kj"} and abs(value) >= 10:
        out = str(int(round(value)))
    elif abs(value) >= 100:
        out = str(int(round(value)))
    elif abs(value) >= 10:
        rounded = round(value * 10.0) / 10.0
        out = str(int(round(rounded))) if abs(rounded - round(rounded)) < 1e-9 else f"{rounded:.1f}".rstrip("0").rstrip(".")
    else:
        rounded = round(value * 100.0) / 100.0
        if abs(rounded) >= 1.0:
            rounded = round(value * 10.0) / 10.0
        out = str(int(round(rounded))) if abs(rounded - round(rounded)) < 1e-9 else f"{rounded:.2f}".rstrip("0").rstrip(".")
    if decimal_sep == ",":
        out = out.replace(".", ",")
    return out


def format_nutrient(value: float | None, unit: str, *, decimal_sep: str = ".") -> str:
    if value is None or not math.isfinite(value):
        return ""
    num = _format_nutrient_number(value, unit, decimal_sep=decimal_sep)
    return f"{num} {unit}".strip() if unit else num


def _normalize_basis_token(raw: str | None) -> str:
    low = str(raw or "").strip().lower()
    if any(tok in low for tok in ("100 g", "100g", "per 100", "pro 100")):
        return "per_100g"
    if any(tok in low for tok in ("total", "whole", "batch", "recipe", "entire", "gesamt")):
        return "total"
    return "per_serving"


def _merge_nutrient_rows(
    components: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], float]:
    """Sum numeric nutrients across weighted components (basis 'total' or 'per_100g')."""
    totals_by_key: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    total_weight_g = 0.0

    for comp in components:
        w = float(comp.get("weight_g") or 0.0)
        if w > 0:
            total_weight_g += w
        c_basis = _normalize_basis_token(comp.get("basis") or "total")
        factor = (w / 100.0) if (c_basis == "per_100g" and w > 0) else 1.0
        for label, raw_val in comp.get("rows") or []:
            num, unit = parse_nutrient_value(raw_val)
            if num is None:
                continue
            key = str(label).strip().lower()
            if key not in totals_by_key:
                totals_by_key[key] = {"label": str(label).strip(), "unit": unit, "value": 0.0}
                order.append(key)
            totals_by_key[key]["value"] += num * factor
            if not totals_by_key[key]["unit"] and unit:
                totals_by_key[key]["unit"] = unit

    return [totals_by_key[k] for k in order], total_weight_g


def _per_aligns_with_servings(per: str, yield_unit: str) -> bool:
    per_low = str(per or "").strip().lower()
    yu_low = str(yield_unit or "").strip().lower()
    if any(tok in per_low for tok in ("serving", "portion", "batch")):
        return True
    if yu_low:
        stem = yu_low.rstrip("s")
        if stem and stem in per_low:
            return True
    return False


def compute_mixed_nutrition(
    rows: list[tuple[str, str]],
    *,
    components: list[dict[str, Any]] | None = None,
    per: str = "per serving",
    base_servings: float = 4.0,
    yield_unit: str = "servings",
    total_weight_g: float | None = None,
    serving_weight_g: float | None = None,
    estimated_weight_g: float | None = None,
    decimal_sep: str = ".",
) -> dict[str, Any]:
    """Compute unified nutrition profile with ``per_100g``, ``total``, and ``per_serving``.

    Supports:
    - **Component mode** (e.g. ``Cooked Spaghetti 500 g`` + ``Bolognese Sauce 375 g``),
      summing all components' nutrients and normalizing by their combined mixed weight.
    - **Simple mode** (backwards-compatible single ``.. nutrition::`` table) combined with
      explicit ``total_weight_g``, explicit ``serving_weight_g``, or ingredient-derived
      ``estimated_weight_g``.
    """
    clean_components: list[dict[str, Any]] = []
    if components:
        for comp in components:
            w = comp.get("weight_g")
            if w is None:
                w = parse_weight_grams(comp.get("weight_raw"))
            w_val = float(w) if (w is not None and float(w) > 0) else 0.0
            c_basis = _normalize_basis_token(comp.get("basis") or "total")
            if c_basis == "per_serving":
                c_basis = "total"
            parsed_rows = []
            for lbl, raw_v in comp.get("rows") or []:
                num, unit = parse_nutrient_value(raw_v)
                if num is not None:
                    parsed_rows.append({"label": str(lbl).strip(), "value": num, "unit": unit, "raw": str(raw_v)})
            clean_components.append(
                {
                    "name": str(comp.get("name") or "Component").strip(),
                    "weight_g": w_val,
                    "weight_raw": str(comp.get("weight_raw") or (f"{format_number(w_val, decimal_sep=decimal_sep)} g" if w_val else "")),
                    "basis": c_basis,
                    "rows": list(comp.get("rows") or []),
                    "nutrients": parsed_rows,
                }
            )

    if clean_components:
        merged, sum_weight = _merge_nutrient_rows(clean_components)
        eff_total_g = float(total_weight_g) if (total_weight_g and total_weight_g > 0) else sum_weight
        weight_source = "explicit_total" if (total_weight_g and total_weight_g > 0) else "components"
        nutrients_total = merged
        nutrients_per_100g: list[dict[str, Any]] = []
        nutrients_per_serving: list[dict[str, Any]] = []
        eff_serv_g = float(serving_weight_g) if (serving_weight_g and serving_weight_g > 0) else None
        if eff_serv_g is None and eff_total_g > 0 and base_servings > 0:
            eff_serv_g = eff_total_g / base_servings

        for item in nutrients_total:
            val_tot = float(item["value"])
            lbl = item["label"]
            unit = item["unit"]
            if eff_total_g > 0:
                v100 = val_tot * (100.0 / eff_total_g)
                nutrients_per_100g.append(
                    {
                        "label": lbl,
                        "value": v100,
                        "unit": unit,
                        "formatted": format_nutrient(v100, unit, decimal_sep=decimal_sep),
                    }
                )
            if base_servings > 0:
                vs = val_tot / base_servings
                nutrients_per_serving.append(
                    {
                        "label": lbl,
                        "value": vs,
                        "unit": unit,
                        "formatted": format_nutrient(vs, unit, decimal_sep=decimal_sep),
                    }
                )

        return {
            "mode": "components",
            "basis": "total",
            "per": per,
            "base_servings": float(base_servings),
            "yield_unit": yield_unit,
            "total_weight_g": round(eff_total_g, 2) if eff_total_g > 0 else None,
            "serving_weight_g": round(eff_serv_g, 2) if (eff_serv_g and eff_serv_g > 0) else None,
            "weight_source": weight_source if eff_total_g > 0 else "none",
            "is_estimated": False,
            "components": [
                {
                    "name": c["name"],
                    "weight_g": round(c["weight_g"], 2),
                    "weight_raw": c["weight_raw"],
                    "basis": c["basis"],
                    "nutrients": c["nutrients"],
                }
                for c in clean_components
            ],
            "nutrients_total": [
                {
                    "label": it["label"],
                    "value": it["value"],
                    "unit": it["unit"],
                    "formatted": format_nutrient(it["value"], it["unit"], decimal_sep=decimal_sep),
                }
                for it in nutrients_total
            ],
            "nutrients_per_100g": nutrients_per_100g,
            "nutrients_per_serving": nutrients_per_serving,
        }

    # Simple single-table mode
    basis = _normalize_basis_token(per)
    parsed_simple: list[dict[str, Any]] = []
    for lbl, raw_v in rows or []:
        num, unit = parse_nutrient_value(raw_v)
        if num is not None:
            parsed_simple.append({"label": str(lbl).strip(), "value": num, "unit": unit})

    exp_total_g = float(total_weight_g) if (total_weight_g and total_weight_g > 0) else None
    exp_serv_g = float(serving_weight_g) if (serving_weight_g and serving_weight_g > 0) else None
    est_total_g = float(estimated_weight_g) if (estimated_weight_g and estimated_weight_g > 0) else None

    eff_total_g: float | None = None
    eff_serv_g: float | None = exp_serv_g
    weight_source = "none"
    is_estimated = False

    nutrients_total = []
    nutrients_per_100g = []
    nutrients_per_serving = []

    if basis == "per_100g":
        eff_total_g = exp_total_g or est_total_g
        if exp_total_g:
            weight_source = "explicit_total"
        elif est_total_g:
            weight_source = "estimated_ingredients"
            is_estimated = True
        for it in parsed_simple:
            v100 = it["value"]
            nutrients_per_100g.append({**it, "formatted": format_nutrient(v100, it["unit"], decimal_sep=decimal_sep)})
            if eff_total_g and eff_total_g > 0:
                vt = v100 * (eff_total_g / 100.0)
                nutrients_total.append({"label": it["label"], "value": vt, "unit": it["unit"], "formatted": format_nutrient(vt, it["unit"], decimal_sep=decimal_sep)})
                if base_servings > 0:
                    vs = vt / base_servings
                    nutrients_per_serving.append({"label": it["label"], "value": vs, "unit": it["unit"], "formatted": format_nutrient(vs, it["unit"], decimal_sep=decimal_sep)})
    elif basis == "total":
        eff_total_g = exp_total_g or est_total_g
        if exp_total_g:
            weight_source = "explicit_total"
        elif est_total_g:
            weight_source = "estimated_ingredients"
            is_estimated = True
        if eff_serv_g is None and eff_total_g and base_servings > 0:
            eff_serv_g = eff_total_g / base_servings
        for it in parsed_simple:
            vt = it["value"]
            nutrients_total.append({**it, "formatted": format_nutrient(vt, it["unit"], decimal_sep=decimal_sep)})
            if eff_total_g and eff_total_g > 0:
                v100 = vt * (100.0 / eff_total_g)
                nutrients_per_100g.append({"label": it["label"], "value": v100, "unit": it["unit"], "formatted": format_nutrient(v100, it["unit"], decimal_sep=decimal_sep)})
            if base_servings > 0:
                vs = vt / base_servings
                nutrients_per_serving.append({"label": it["label"], "value": vs, "unit": it["unit"], "formatted": format_nutrient(vs, it["unit"], decimal_sep=decimal_sep)})
    else:
        # per serving / per portion / per slice / per bun
        if exp_serv_g and exp_serv_g > 0:
            if exp_total_g:
                eff_total_g = exp_total_g
                weight_source = "explicit_total"
            elif base_servings > 0 and _per_aligns_with_servings(per, yield_unit):
                eff_total_g = exp_serv_g * base_servings
                weight_source = "serving_weight"
            elif est_total_g:
                eff_total_g = est_total_g
                weight_source = "estimated_ingredients"
                is_estimated = True
            for it in parsed_simple:
                vs = it["value"]
                v100 = vs * (100.0 / exp_serv_g)
                nutrients_per_serving.append({**it, "formatted": format_nutrient(vs, it["unit"], decimal_sep=decimal_sep)})
                nutrients_per_100g.append({"label": it["label"], "value": v100, "unit": it["unit"], "formatted": format_nutrient(v100, it["unit"], decimal_sep=decimal_sep)})
                if eff_total_g and eff_total_g > 0:
                    vt = v100 * (eff_total_g / 100.0)
                    nutrients_total.append({"label": it["label"], "value": vt, "unit": it["unit"], "formatted": format_nutrient(vt, it["unit"], decimal_sep=decimal_sep)})
        else:
            eff_total_g = exp_total_g or est_total_g
            if exp_total_g:
                weight_source = "explicit_total"
            elif est_total_g:
                weight_source = "estimated_ingredients"
                is_estimated = True
            if eff_total_g and base_servings > 0:
                eff_serv_g = eff_total_g / base_servings
            for it in parsed_simple:
                vs = it["value"]
                nutrients_per_serving.append({**it, "formatted": format_nutrient(vs, it["unit"], decimal_sep=decimal_sep)})
                if eff_total_g and eff_total_g > 0 and base_servings > 0:
                    vt = vs * base_servings
                    v100 = vt * (100.0 / eff_total_g)
                    nutrients_total.append({"label": it["label"], "value": vt, "unit": it["unit"], "formatted": format_nutrient(vt, it["unit"], decimal_sep=decimal_sep)})
                    nutrients_per_100g.append({"label": it["label"], "value": v100, "unit": it["unit"], "formatted": format_nutrient(v100, it["unit"], decimal_sep=decimal_sep)})

    return {
        "mode": "simple",
        "basis": basis,
        "per": per,
        "base_servings": float(base_servings),
        "yield_unit": yield_unit,
        "total_weight_g": round(eff_total_g, 2) if (eff_total_g and eff_total_g > 0) else None,
        "serving_weight_g": round(eff_serv_g, 2) if (eff_serv_g and eff_serv_g > 0) else None,
        "weight_source": weight_source,
        "is_estimated": is_estimated,
        "components": [],
        "nutrients_total": nutrients_total,
        "nutrients_per_100g": nutrients_per_100g,
        "nutrients_per_serving": nutrients_per_serving,
    }


def compute_portion_nutrients(
    profile: dict[str, Any],
    eaten_grams: float,
    *,
    decimal_sep: str = ".",
) -> dict[str, Any]:
    """Calculate exact nutrient amounts for *eaten_grams* of a mixed dish."""
    grams = max(0.0, float(eaten_grams))
    total_w = profile.get("total_weight_g")
    per_100g = list(profile.get("nutrients_per_100g") or [])
    totals = list(profile.get("nutrients_total") or [])

    batch_pct: float | None = None
    nutrients_out: list[dict[str, Any]] = []
    if total_w and float(total_w) > 0 and totals:
        ratio = grams / float(total_w)
        batch_pct = ratio * 100.0
        for item in totals:
            val = float(item["value"]) * ratio
            nutrients_out.append(
                {
                    "label": item["label"],
                    "value": val,
                    "unit": item["unit"],
                    "formatted": format_nutrient(val, item["unit"], decimal_sep=decimal_sep),
                }
            )
    elif per_100g:
        if total_w and float(total_w) > 0:
            batch_pct = (grams / float(total_w)) * 100.0
        ratio100 = grams / 100.0
        for item in per_100g:
            val = float(item["value"]) * ratio100
            nutrients_out.append(
                {
                    "label": item["label"],
                    "value": val,
                    "unit": item["unit"],
                    "formatted": format_nutrient(val, item["unit"], decimal_sep=decimal_sep),
                }
            )

    return {
        "eaten_grams": grams,
        "total_weight_g": float(total_w) if total_w else None,
        "batch_percent": round(batch_pct, 1) if batch_pct is not None else None,
        "nutrients": nutrients_out,
    }
