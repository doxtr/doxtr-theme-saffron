"""Recipe import, cleaning, image download, and local fork utilities for Doxtr Saffron."""

from __future__ import annotations

import gzip
import html as _html
import json
import mimetypes
import os
import re
import unicodedata
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path
from typing import Any

from .nutrition_db import (
    DEFAULT_NUTRITION_FIELDS,
    NutritionLookupEngine,
    compute_recipe_nutrition_from_ingredients,
    profile_to_schema_nutrition,
)
from .schema_recipe import load_schema_recipe, schema_to_saffron_model

_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36 doxtr-saffron"
)

_BLOAT_KEYS = frozenset(
    {
        "review",
        "video",
        "publisher",
        "mainEntityOfPage",
        "comment",
        "commentCount",
        "interactionStatistic",
        "potentialAction",
        "thumbnailUrl",
        "speakable",
        "@id",
    }
)

_CONTENT_TYPE_TO_EXT = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/avif": ".avif",
}

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def _slugify(text: str) -> str:
    norm = unicodedata.normalize("NFKD", str(text or ""))
    ascii_text = norm.encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")
    return slug or "recipe"


def _clean_text(value: Any) -> str:
    if value is None:
        return ""
    raw = str(value)
    unescaped = _html.unescape(raw)
    stripped = _TAG_RE.sub(" ", unescaped)
    return _WS_RE.sub(" ", stripped).strip()


def _is_http_url(raw: str) -> bool:
    parsed = urllib.parse.urlparse(str(raw or "").strip())
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def fetch_url_text(url: str, *, timeout: int = 20) -> str:
    """Fetch HTML/JSON-LD/RDF text from an ``http://`` or ``https://`` URL."""
    if not _is_http_url(url):
        raise ValueError(f"Unsupported URL scheme (expected http/https): {url}")
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": _USER_AGENT,
            "Accept": "text/html,application/ld+json,application/json,text/plain;q=0.9,*/*;q=0.8",
            "Accept-Encoding": "gzip, identity",
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read()
        encoding = str(resp.headers.get("Content-Encoding", "") or "").lower()
        if "gzip" in encoding:
            data = gzip.decompress(data)
        charset = resp.headers.get_content_charset() or "utf-8"
        try:
            return data.decode(charset, errors="replace")
        except LookupError:
            return data.decode("utf-8", errors="replace")


def _extract_image(image_raw: Any) -> str | dict[str, Any] | None:
    if image_raw is None:
        return None
    if isinstance(image_raw, str):
        val = image_raw.strip()
        return val or None
    if isinstance(image_raw, list):
        for item in image_raw:
            extracted = _extract_image(item)
            if extracted is not None:
                return extracted
        return None
    if isinstance(image_raw, dict):
        url = image_raw.get("url") or image_raw.get("contentUrl") or ""
        if isinstance(url, list):
            url = url[0] if url else ""
        url_str = str(url or "").strip()
        if not url_str:
            return None
        caption = _clean_text(image_raw.get("caption") or image_raw.get("name") or "")
        if caption:
            return {"@type": "ImageObject", "url": url_str, "caption": caption}
        return {"@type": "ImageObject", "url": url_str}
    return None


def _get_image_url(image_field: Any) -> str:
    if isinstance(image_field, str):
        return image_field.strip()
    if isinstance(image_field, dict):
        return str(image_field.get("url") or image_field.get("contentUrl") or "").strip()
    return ""


def _set_image_url(existing: Any, new_url: str) -> str | dict[str, Any]:
    if isinstance(existing, dict):
        out = dict(existing)
        out.setdefault("@type", "ImageObject")
        out["url"] = new_url
        return out
    return {"@type": "ImageObject", "url": new_url}


def _clean_instructions(raw_instructions: Any) -> list[dict[str, Any]]:
    if raw_instructions is None:
        return []
    out: list[dict[str, Any]] = []

    def _visit(item: Any) -> None:
        if item is None:
            return
        if isinstance(item, str):
            text = _clean_text(item)
            if text:
                out.append({"@type": "HowToStep", "text": text})
            return
        if isinstance(item, list):
            for sub in item:
                _visit(sub)
            return
        if isinstance(item, dict):
            itype = str(item.get("@type") or "").strip()
            if itype == "HowToSection" or "itemListElement" in item:
                elements = item.get("itemListElement") or []
                _visit(elements)
                return
            if itype == "HowToTip":
                tip: dict[str, Any] = {"@type": "HowToTip"}
                if item.get("additionalType"):
                    tip["additionalType"] = str(item["additionalType"]).strip()
                tip_name = _clean_text(item.get("name") or "")
                tip_text = _clean_text(item.get("text") or item.get("description") or "")
                if tip_name:
                    tip["name"] = tip_name
                if tip_text:
                    tip["text"] = tip_text
                    out.append(tip)
                return
            step_text = _clean_text(item.get("text") or item.get("name") or item.get("description") or "")
            if step_text:
                step: dict[str, Any] = {"@type": "HowToStep", "text": step_text}
                step_name = _clean_text(item.get("name") or "")
                if step_name and step_name != step_text and len(step_name) <= 80:
                    step["name"] = step_name
                out.append(step)

    _visit(raw_instructions)
    return out


def clean_schema_recipe(
    schema_dict: dict[str, Any],
    *,
    source_ref: str = "",
    title_override: str | None = None,
    slug_override: str | None = None,
    author_override: str | None = None,
    servings_override: str | None = None,
    force_date_today: bool = False,
) -> dict[str, Any]:
    """Normalize and strip blog bloat from a parsed ``schema.org/Recipe`` dict."""
    cleaned: dict[str, Any] = {}
    for key, val in schema_dict.items():
        if key in _BLOAT_KEYS:
            continue
        cleaned[key] = val

    cleaned["@context"] = "https://schema.org"
    cleaned["@type"] = "Recipe"

    raw_name = title_override if title_override is not None else cleaned.get("name")
    name = _clean_text(raw_name) or "Untitled Recipe"
    cleaned["name"] = name

    slug_src = slug_override or title_override or str(cleaned.get("identifier") or "") or name
    cleaned["identifier"] = _slugify(slug_src)

    if cleaned.get("description") is not None:
        desc = _clean_text(cleaned.get("description"))
        if desc:
            cleaned["description"] = desc
        else:
            cleaned.pop("description", None)

    if author_override is not None and author_override.strip():
        cleaned["author"] = {"@type": "Person", "name": author_override.strip()}

    if servings_override is not None and servings_override.strip():
        cleaned["recipeYield"] = servings_override.strip()

    if force_date_today or not str(cleaned.get("datePublished") or "").strip():
        cleaned["datePublished"] = date.today().isoformat()

    if source_ref:
        cleaned["isBasedOn"] = source_ref

    image_obj = _extract_image(cleaned.get("image"))
    if image_obj is not None:
        cleaned["image"] = image_obj
    else:
        cleaned.pop("image", None)

    raw_ings = cleaned.get("recipeIngredient")
    if isinstance(raw_ings, str):
        raw_ings = [line for line in raw_ings.splitlines() if line.strip()]
    if isinstance(raw_ings, list):
        ing_clean = [_clean_text(i) for i in raw_ings]
        cleaned["recipeIngredient"] = [i for i in ing_clean if i]

    if "recipeInstructions" in cleaned:
        cleaned["recipeInstructions"] = _clean_instructions(cleaned.get("recipeInstructions"))

    # Keep canonical key ordering at the top for human-friendly diffable JSON-LD files
    preferred_order = (
        "@context",
        "@type",
        "identifier",
        "name",
        "description",
        "author",
        "datePublished",
        "isBasedOn",
        "recipeYield",
        "prepTime",
        "cookTime",
        "totalTime",
        "recipeCategory",
        "recipeCuisine",
        "suitableForDiet",
        "keywords",
        "image",
        "aggregateRating",
        "recipeIngredient",
        "recipeInstructions",
        "tool",
        "nutrition",
        "hasPart",
        "additionalProperty",
    )
    ordered: dict[str, Any] = {}
    for k in preferred_order:
        if k in cleaned:
            ordered[k] = cleaned[k]
    for k, v in cleaned.items():
        if k not in ordered:
            ordered[k] = v
    return ordered


def _guess_image_ext(image_url: str, content_type: str) -> str:
    ctype = (content_type or "").split(";", 1)[0].strip().lower()
    if ctype in _CONTENT_TYPE_TO_EXT:
        return _CONTENT_TYPE_TO_EXT[ctype]
    parsed = urllib.parse.urlparse(image_url)
    ext = Path(parsed.path).suffix.lower()
    if ext in (".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif"):
        return ".jpg" if ext == ".jpeg" else ext
    guessed = mimetypes.guess_extension(ctype) if ctype else None
    if guessed in (".jpg", ".jpe", ".jpeg", ".png", ".webp", ".gif"):
        return ".jpg" if guessed in (".jpe", ".jpeg") else guessed
    return ".jpg"


def download_recipe_image(
    image_url: str,
    *,
    images_dir: Path,
    slug: str,
    out_dir: Path,
    timeout: int = 20,
) -> str:
    """Download a remote hero image and return its relative POSIX path from ``out_dir``."""
    if not _is_http_url(image_url):
        raise ValueError(f"Unsupported image URL scheme: {image_url}")
    req = urllib.request.Request(
        image_url,
        headers={
            "User-Agent": _USER_AGENT,
            "Accept": "image/avif,image/webp,image/png,image/jpeg,image/*;q=0.8",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read()
        ext = _guess_image_ext(image_url, str(resp.headers.get("Content-Type", "") or ""))
    images_dir.mkdir(parents=True, exist_ok=True)
    target = images_dir / f"{_slugify(slug)}{ext}"
    target.write_bytes(data)
    rel = os.path.relpath(target.resolve(), out_dir.resolve()).replace(os.sep, "/")
    return rel


def write_rst_wrapper(rst_path: Path, title: str, jsonld_filename: str) -> None:
    """Write an optional classic Sphinx ``.rst`` wrapper referencing a ``.jsonld`` file."""
    clean_title = _clean_text(title) or "Recipe"
    underline = "=" * max(len(clean_title), 6)
    content = (
        f"{clean_title}\n"
        f"{underline}\n\n"
        f".. recipe::\n"
        f"   :file: {jsonld_filename}\n"
    )
    rst_path.write_text(content, encoding="utf-8")


def attach_nutrition_profile(
    schema_dict: dict[str, Any],
    profile: dict[str, Any],
) -> dict[str, Any]:
    """Return a copy of ``schema_dict`` with ``nutrition`` and ``nutritionSource`` populated."""
    out = dict(schema_dict)
    out.setdefault("@context", "https://schema.org")
    out.setdefault("@type", "Recipe")
    out["nutrition"] = profile_to_schema_nutrition(profile)
    props: list[dict[str, Any]] = []
    existing = out.get("additionalProperty")
    if isinstance(existing, list):
        for p in existing:
            if isinstance(p, dict) and p.get("name") != "nutritionSource":
                props.append(dict(p))
    if profile.get("nutrition_source"):
        props.append(
            {
                "@type": "PropertyValue",
                "name": "nutritionSource",
                "value": profile["nutrition_source"],
            }
        )
    if props:
        out["additionalProperty"] = props
    return out


def import_recipe(
    source: str,
    *,
    out_dir: Path,
    slug: str | None = None,
    title: str | None = None,
    fmt: str | None = None,
    download_image: bool = False,
    images_dir: Path | None = None,
    with_rst: bool = False,
    compute_nutrition: bool = False,
    db_path: Path | None = None,
    pantry_path: Path | None = None,
    force: bool = False,
    timeout: int = 20,
) -> dict[str, Any]:
    """Import a recipe from a URL or local file into a clean ``<slug>.jsonld`` file."""
    src_str = str(source or "").strip()
    if not src_str:
        raise ValueError("Recipe source URL or file path is required.")

    is_url = _is_http_url(src_str)
    if is_url:
        raw_text = fetch_url_text(src_str, timeout=timeout)
        filename_hint: str | None = src_str
        source_ref = src_str
    else:
        src_path = Path(src_str).expanduser()
        if not src_path.is_file():
            raise FileNotFoundError(f"Recipe source file not found: {src_path}")
        raw_text = src_path.read_text(encoding="utf-8")
        filename_hint = str(src_path)
        source_ref = src_path.name

    parsed, detected_fmt = load_schema_recipe(raw_text, fmt=fmt, filename=filename_hint)
    cleaned = clean_schema_recipe(
        parsed,
        source_ref=source_ref,
        title_override=title,
        slug_override=slug,
    )

    out_path_dir = Path(out_dir).expanduser()
    out_path_dir.mkdir(parents=True, exist_ok=True)
    final_slug = str(cleaned["identifier"])
    output_path = out_path_dir / f"{final_slug}.jsonld"
    if output_path.exists() and not force:
        raise FileExistsError(
            f"Destination already exists: {output_path} (pass --force to overwrite)"
        )

    rst_path: Path | None = None
    if with_rst:
        rst_path = out_path_dir / f"{final_slug}.rst"
        if rst_path.exists() and not force:
            raise FileExistsError(
                f"Destination already exists: {rst_path} (pass --force to overwrite)"
            )

    saved_image_path: str | None = None
    img_url = _get_image_url(cleaned.get("image"))
    if download_image and _is_http_url(img_url):
        resolved_images_dir = (
            Path(images_dir).expanduser()
            if images_dir is not None
            else (
                out_path_dir.parent / "images"
                if (out_path_dir.parent / "images").is_dir() or out_path_dir.parent != out_path_dir
                else out_path_dir / "images"
            )
        )
        rel_img = download_recipe_image(
            img_url,
            images_dir=resolved_images_dir,
            slug=final_slug,
            out_dir=out_path_dir,
            timeout=timeout,
        )
        cleaned["image"] = _set_image_url(cleaned.get("image"), rel_img)
        saved_image_path = str((out_path_dir / rel_img).resolve())

    nutrition_computed = False
    if compute_nutrition:
        model = schema_to_saffron_model(cleaned)
        engine = NutritionLookupEngine(db_path=db_path, pantry_path=pantry_path)
        profile = compute_recipe_nutrition_from_ingredients(
            list(model.get("ingredients") or []),
            base_servings=float(model.get("base_servings") or 4.0),
            yield_unit=str(model.get("yield_unit") or "servings"),
            engine=engine,
            nutrient_fields=DEFAULT_NUTRITION_FIELDS,
        )
        if profile.get("nutrients_per_100g") or profile.get("nutrients_per_serving"):
            cleaned = attach_nutrition_profile(cleaned, profile)
            nutrition_computed = True

    output_path.write_text(
        json.dumps(cleaned, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    if rst_path is not None:
        write_rst_wrapper(rst_path, str(cleaned["name"]), output_path.name)

    return {
        "output_path": str(output_path),
        "rst_path": str(rst_path) if rst_path is not None else None,
        "slug": final_slug,
        "title": str(cleaned["name"]),
        "format": detected_fmt,
        "image_path": saved_image_path,
        "ingredients_count": len(cleaned.get("recipeIngredient") or []),
        "steps_count": len(cleaned.get("recipeInstructions") or []),
        "nutrition_computed": nutrition_computed,
    }


def fork_recipe(
    source_file: Path,
    *,
    out_dir: Path | None = None,
    title: str | None = None,
    slug: str | None = None,
    author: str | None = None,
    servings: str | None = None,
    with_rst: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    """Fork a local recipe file into a new ``<slug>.jsonld`` copy referencing the original."""
    src_path = Path(source_file).expanduser().resolve()
    if not src_path.is_file():
        raise FileNotFoundError(f"Source recipe file not found: {src_path}")

    raw_text = src_path.read_text(encoding="utf-8")
    parsed, detected_fmt = load_schema_recipe(raw_text, filename=str(src_path))
    orig_id = str(parsed.get("identifier") or src_path.stem).strip()
    orig_name = _clean_text(parsed.get("name") or src_path.stem)

    if title is not None and title.strip():
        new_title = title.strip()
    elif slug is not None and slug.strip():
        new_title = orig_name
    else:
        new_title = f"{orig_name} (Copy)"

    if slug is not None and slug.strip():
        new_slug = _slugify(slug)
    elif title is not None and title.strip():
        new_slug = _slugify(new_title)
    else:
        new_slug = f"{_slugify(orig_id)}-copy"

    source_ref = f"{orig_id} ({src_path.name})" if orig_id else src_path.name
    cleaned = clean_schema_recipe(
        parsed,
        source_ref=source_ref,
        title_override=new_title,
        slug_override=new_slug,
        author_override=author,
        servings_override=servings,
        force_date_today=True,
    )

    dest_dir = Path(out_dir).expanduser().resolve() if out_dir is not None else src_path.parent
    dest_dir.mkdir(parents=True, exist_ok=True)
    output_path = dest_dir / f"{new_slug}.jsonld"
    if output_path.exists() and not force:
        raise FileExistsError(
            f"Destination already exists: {output_path} (pass --force to overwrite)"
        )

    rst_path: Path | None = None
    if with_rst:
        rst_path = dest_dir / f"{new_slug}.rst"
        if rst_path.exists() and not force:
            raise FileExistsError(
                f"Destination already exists: {rst_path} (pass --force to overwrite)"
            )

    # Rewrite relative local image path when forking across chapter folders
    img_url = _get_image_url(cleaned.get("image"))
    if img_url and not _is_http_url(img_url) and not img_url.startswith("data:") and dest_dir != src_path.parent:
        candidate_img = (src_path.parent / img_url).resolve()
        if candidate_img.is_file():
            rel_img = os.path.relpath(candidate_img, dest_dir).replace(os.sep, "/")
            cleaned["image"] = _set_image_url(cleaned.get("image"), rel_img)

    output_path.write_text(
        json.dumps(cleaned, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    if rst_path is not None:
        write_rst_wrapper(rst_path, str(cleaned["name"]), output_path.name)

    return {
        "output_path": str(output_path),
        "rst_path": str(rst_path) if rst_path is not None else None,
        "slug": new_slug,
        "title": str(cleaned["name"]),
        "format": detected_fmt,
        "is_based_on": source_ref,
        "ingredients_count": len(cleaned.get("recipeIngredient") or []),
        "steps_count": len(cleaned.get("recipeInstructions") or []),
    }


__all__ = [
    "attach_nutrition_profile",
    "clean_schema_recipe",
    "download_recipe_image",
    "fetch_url_text",
    "fork_recipe",
    "import_recipe",
    "write_rst_wrapper",
]
