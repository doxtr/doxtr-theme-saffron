"""Recipe import, cleaning, image download, and local fork utilities for Doxtr Saffron."""

from __future__ import annotations

import gzip
import html as _html
import json
import mimetypes
import os
import re
import shutil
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
from .schema_recipe import apply_auto_categories, load_schema_recipe, schema_to_saffron_model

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


def _extract_images_list(image_raw: Any) -> list[dict[str, Any]]:
    """Extract all images as deduplicated ``ImageObject`` dicts, preserving order and captions."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()

    def _visit(item: Any) -> None:
        if item is None:
            return
        if isinstance(item, list):
            for sub in item:
                _visit(sub)
            return
        if isinstance(item, str):
            val = item.strip()
            if val and val not in seen:
                seen.add(val)
                out.append({"@type": "ImageObject", "url": val})
            return
        if isinstance(item, dict):
            raw_url = item.get("url") or item.get("contentUrl") or ""
            urls = [str(u).strip() for u in raw_url if str(u or "").strip()] if isinstance(raw_url, list) else (
                [str(raw_url).strip()] if str(raw_url or "").strip() else []
            )
            caption = _clean_text(item.get("caption") or item.get("name") or "")
            for url_str in urls:
                if url_str not in seen:
                    seen.add(url_str)
                    entry: dict[str, Any] = {"@type": "ImageObject", "url": url_str}
                    if caption:
                        entry["caption"] = caption
                    out.append(entry)

    _visit(image_raw)
    return out


def _serialize_image_list(items: list[dict[str, Any]]) -> dict[str, Any] | list[dict[str, Any]] | None:
    if not items:
        return None
    if len(items) == 1:
        return items[0]
    return items


def _extract_image(image_raw: Any) -> str | dict[str, Any] | None:
    items = _extract_images_list(image_raw)
    return items[0] if items else None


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
                step_imgs = _extract_images_list(item.get("image"))
                if step_imgs:
                    step["image"] = _serialize_image_list(step_imgs)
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
    include_extra_images: bool = True,
    auto_categorize: bool = True,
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

    image_items = _extract_images_list(cleaned.get("image"))
    if not include_extra_images and len(image_items) > 1:
        image_items = image_items[:1]
    serialized_imgs = _serialize_image_list(image_items)
    if serialized_imgs is not None:
        cleaned["image"] = serialized_imgs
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

    if auto_categorize:
        cleaned = apply_auto_categories(cleaned)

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


def _transfer_image_asset(
    raw_ref: str,
    *,
    images_dir: Path,
    file_stem: str,
    out_dir: Path,
    source_base_url: str = "",
    source_dir: Path | None = None,
    cache: dict[str, str] | None = None,
    timeout: int = 20,
) -> tuple[str, str] | None:
    """Download a remote image or copy a local image into ``images_dir``.

    Returns ``(rel_posix_path_from_out_dir, abs_dest_path)`` or ``None`` if unavailable.
    """
    ref = str(raw_ref or "").strip()
    if not ref or ref.startswith("data:"):
        return None
    if _is_http_url(ref):
        key = ref
        if cache is not None and key in cache:
            rel_cached = cache[key]
            return rel_cached, str((out_dir / rel_cached).resolve())
        rel = download_recipe_image(ref, images_dir=images_dir, slug=file_stem, out_dir=out_dir, timeout=timeout)
        if cache is not None:
            cache[key] = rel
        return rel, str((out_dir / rel).resolve())
    if source_base_url and _is_http_url(source_base_url):
        abs_url = urllib.parse.urljoin(source_base_url, ref)
        if cache is not None and abs_url in cache:
            rel_cached = cache[abs_url]
            return rel_cached, str((out_dir / rel_cached).resolve())
        rel = download_recipe_image(abs_url, images_dir=images_dir, slug=file_stem, out_dir=out_dir, timeout=timeout)
        if cache is not None:
            cache[abs_url] = rel
        return rel, str((out_dir / rel).resolve())
    if source_dir is not None:
        cand = (source_dir / ref).resolve()
        if cand.is_file():
            key = str(cand)
            if cache is not None and key in cache:
                rel_cached = cache[key]
                return rel_cached, str((out_dir / rel_cached).resolve())
            ext = cand.suffix.lower() or ".jpg"
            if ext == ".jpeg":
                ext = ".jpg"
            images_dir.mkdir(parents=True, exist_ok=True)
            target = images_dir / f"{_slugify(file_stem)}{ext}"
            if cand != target.resolve():
                shutil.copy2(cand, target)
            rel = os.path.relpath(target.resolve(), out_dir.resolve()).replace(os.sep, "/")
            if cache is not None:
                cache[key] = rel
            return rel, str(target.resolve())
    return None


def import_recipe(
    source: str,
    *,
    out_dir: Path,
    slug: str | None = None,
    title: str | None = None,
    fmt: str | None = None,
    download_image: bool = False,
    include_extra_images: bool = True,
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
    src_parent: Path | None = None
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
        src_parent = src_path.resolve().parent

    parsed, detected_fmt = load_schema_recipe(raw_text, fmt=fmt, filename=filename_hint)
    cleaned = clean_schema_recipe(
        parsed,
        source_ref=source_ref,
        title_override=title,
        slug_override=slug,
        include_extra_images=include_extra_images,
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
    extra_image_paths: list[str] = []
    step_image_paths: list[str] = []
    images_transferred = 0
    if download_image:
        resolved_images_dir = (
            Path(images_dir).expanduser()
            if images_dir is not None
            else (
                out_path_dir.parent / "images"
                if (out_path_dir.parent / "images").is_dir() or out_path_dir.parent != out_path_dir
                else out_path_dir / "images"
            )
        )
        cache: dict[str, str] = {}
        seen_abs: set[str] = set()

        top_items = _extract_images_list(cleaned.get("image"))
        new_top: list[dict[str, Any]] = []
        for idx, img_obj in enumerate(top_items):
            stem = final_slug if idx == 0 else f"{final_slug}-photo-{idx + 1}"
            raw_u = str(img_obj.get("url") or "")
            if idx == 0:
                transferred = _transfer_image_asset(
                    raw_u,
                    images_dir=resolved_images_dir,
                    file_stem=stem,
                    out_dir=out_path_dir,
                    source_base_url=source_ref if is_url else "",
                    source_dir=src_parent,
                    cache=cache,
                    timeout=timeout,
                )
            else:
                try:
                    transferred = _transfer_image_asset(
                        raw_u,
                        images_dir=resolved_images_dir,
                        file_stem=stem,
                        out_dir=out_path_dir,
                        source_base_url=source_ref if is_url else "",
                        source_dir=src_parent,
                        cache=cache,
                        timeout=timeout,
                    )
                except Exception:
                    transferred = None
            if transferred is not None:
                rel_p, abs_p = transferred
                updated_obj = dict(img_obj)
                updated_obj["url"] = rel_p
                new_top.append(updated_obj)
                if abs_p not in seen_abs:
                    seen_abs.add(abs_p)
                    images_transferred += 1
                if idx == 0:
                    saved_image_path = abs_p
                else:
                    extra_image_paths.append(abs_p)
            else:
                new_top.append(img_obj)
        serialized_top = _serialize_image_list(new_top)
        if serialized_top is not None:
            cleaned["image"] = serialized_top

        # Step images are ALWAYS transferred even when include_extra_images=False
        step_num = 0
        for inst in cleaned.get("recipeInstructions") or []:
            if not isinstance(inst, dict) or inst.get("@type") == "HowToTip":
                continue
            step_num += 1
            step_imgs = _extract_images_list(inst.get("image"))
            if not step_imgs:
                continue
            new_step_imgs: list[dict[str, Any]] = []
            for s_idx, s_obj in enumerate(step_imgs, start=1):
                stem = (
                    f"{final_slug}-step-{step_num}"
                    if len(step_imgs) == 1
                    else f"{final_slug}-step-{step_num}-{s_idx}"
                )
                try:
                    transferred = _transfer_image_asset(
                        str(s_obj.get("url") or ""),
                        images_dir=resolved_images_dir,
                        file_stem=stem,
                        out_dir=out_path_dir,
                        source_base_url=source_ref if is_url else "",
                        source_dir=src_parent,
                        cache=cache,
                        timeout=timeout,
                    )
                except Exception:
                    transferred = None
                if transferred is not None:
                    rel_p, abs_p = transferred
                    upd = dict(s_obj)
                    upd["url"] = rel_p
                    new_step_imgs.append(upd)
                    step_image_paths.append(abs_p)
                    if abs_p not in seen_abs:
                        seen_abs.add(abs_p)
                        images_transferred += 1
                else:
                    new_step_imgs.append(s_obj)
            ser_step = _serialize_image_list(new_step_imgs)
            if ser_step is not None:
                inst["image"] = ser_step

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
        "extra_image_paths": extra_image_paths,
        "step_image_paths": step_image_paths,
        "images_downloaded": images_transferred,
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
    include_extra_images: bool = True,
    copy_images: bool = False,
    images_dir: Path | None = None,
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
        include_extra_images=include_extra_images,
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

    copied_images: list[str] = []
    cache: dict[str, str] = {}
    resolved_images_dir = (
        Path(images_dir).expanduser().resolve()
        if images_dir is not None
        else (
            dest_dir.parent / "images"
            if (dest_dir.parent / "images").is_dir()
            else dest_dir / "images"
        )
    )

    def _rewrite_or_copy(img_obj: dict[str, Any], stem: str) -> dict[str, Any]:
        raw_u = str(img_obj.get("url") or "").strip()
        if not raw_u or _is_http_url(raw_u) or raw_u.startswith("data:"):
            return img_obj
        candidate = (src_path.parent / raw_u).resolve()
        if not candidate.is_file():
            return img_obj
        upd = dict(img_obj)
        if copy_images:
            transferred = _transfer_image_asset(
                raw_u,
                images_dir=resolved_images_dir,
                file_stem=stem,
                out_dir=dest_dir,
                source_dir=src_path.parent,
                cache=cache,
            )
            if transferred is not None:
                rel_p, abs_p = transferred
                upd["url"] = rel_p
                if abs_p not in copied_images:
                    copied_images.append(abs_p)
        elif dest_dir != src_path.parent:
            upd["url"] = os.path.relpath(candidate, dest_dir).replace(os.sep, "/")
        return upd

    top_items = _extract_images_list(cleaned.get("image"))
    if top_items:
        new_top = [
            _rewrite_or_copy(obj, new_slug if idx == 0 else f"{new_slug}-photo-{idx + 1}")
            for idx, obj in enumerate(top_items)
        ]
        cleaned["image"] = _serialize_image_list(new_top)

    step_num = 0
    for inst in cleaned.get("recipeInstructions") or []:
        if not isinstance(inst, dict) or inst.get("@type") == "HowToTip":
            continue
        step_num += 1
        s_imgs = _extract_images_list(inst.get("image"))
        if not s_imgs:
            continue
        new_s = [
            _rewrite_or_copy(
                obj,
                f"{new_slug}-step-{step_num}" if len(s_imgs) == 1 else f"{new_slug}-step-{step_num}-{s_idx}",
            )
            for s_idx, obj in enumerate(s_imgs, start=1)
        ]
        inst["image"] = _serialize_image_list(new_s)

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
        "copied_images": copied_images,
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
