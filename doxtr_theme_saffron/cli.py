"""Command-line interface for Doxtr Saffron nutrition database and recipe enrichment."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any, Sequence

from .nutrition_db import (
    DEFAULT_DB_PATH,
    DEFAULT_NUTRITION_FIELDS,
    NutritionLookupEngine,
    compute_recipe_nutrition_from_ingredients,
    download_file,
    import_bls_file,
    import_custom_file,
    import_usda_json,
    init_nutrition_db,
    lookup_openfoodfacts,
    profile_to_schema_nutrition,
    resolve_latest_usda_zip_url,
    save_food_to_pantry,
    upsert_foods,
)
from .quantities import parse_weight_grams
from .schema_recipe import load_schema_recipe, schema_to_saffron_model


def _resolve_db_arg(raw: str | None) -> Path:
    if raw:
        return Path(raw).expanduser()
    return DEFAULT_DB_PATH


def _cmd_info(args: argparse.Namespace) -> int:
    engine = NutritionLookupEngine(
        db_path=_resolve_db_arg(args.db),
        pantry_path=Path(args.pantry).expanduser() if args.pantry else None,
    )
    info = engine.db_info()
    if args.json:
        print(json.dumps(info, indent=2, ensure_ascii=False))
        return 0
    print(f"Bundled base DB : {info['bundled_count']} ingredients ({info['bundled_source']})")
    print(f"Bundled path    : {info['bundled_path']}")
    sq_status = f"{info['sqlite_count']} foods" if info["sqlite_exists"] else "not initialized"
    print(f"SQLite DB       : {info['sqlite_path']} ({sq_status})")
    if info["sqlite_sources"]:
        print(f"SQLite sources  : {', '.join(info['sqlite_sources'])}")
    if info["pantry_path"]:
        p_status = (
            f"{info['pantry_count']} foods, {info['pantry_aliases']} aliases, {info['pantry_skip']} skip"
            if info["pantry_exists"]
            else "not found"
        )
        print(f"Pantry file     : {info['pantry_path']} ({p_status})")
    return 0


def _cmd_import(args: argparse.Namespace) -> int:
    db_path = _resolve_db_arg(args.db)
    src = args.source
    file_path = Path(args.file).expanduser() if args.file else None

    if src in ("usda-foundation", "usda-sr-legacy"):
        if args.download or file_path is None:
            ds_key = "foundation" if src == "usda-foundation" else "sr-legacy"
            url = resolve_latest_usda_zip_url(ds_key)
            print(f"Downloading {url} ...", file=sys.stderr)
            with tempfile.TemporaryDirectory(prefix="doxtr-saffron-usda-") as tmp_dir:
                tmp_zip = Path(tmp_dir) / Path(url).name
                download_file(url, tmp_zip)
                label = (
                    "USDA FoodData Central Foundation Foods (CC0 1.0)"
                    if ds_key == "foundation"
                    else "USDA FoodData Central SR Legacy (CC0 1.0)"
                )
                result = import_usda_json(tmp_zip, db_path, source_label=label)
        else:
            label = (
                "USDA FoodData Central Foundation Foods (CC0 1.0)"
                if src == "usda-foundation"
                else "USDA FoodData Central SR Legacy (CC0 1.0)"
            )
            result = import_usda_json(file_path, db_path, source_label=label)
    elif src == "bls":
        if file_path is None:
            print("error: --file is required for --source bls (download from https://blsdb.de/)", file=sys.stderr)
            return 2
        result = import_bls_file(file_path, db_path)
    else:
        if file_path is None:
            print(f"error: --file is required for --source {src}", file=sys.stderr)
            return 2
        result = import_custom_file(file_path, db_path)

    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


def _cmd_lookup(args: argparse.Namespace) -> int:
    db_path = _resolve_db_arg(args.db)
    pantry_path = Path(args.pantry).expanduser() if args.pantry else None
    query = " ".join(args.query or []).strip()
    barcode = (args.barcode or "").strip()
    if not query and not barcode:
        print("error: provide a search QUERY or --barcode CODE", file=sys.stderr)
        return 2

    hits: list[dict[str, Any]] = []
    hit_records = []

    if args.source in ("local", "all") and query:
        engine = NutritionLookupEngine(db_path=db_path, pantry_path=pantry_path)
        for rec, score in engine.search(query, limit=args.limit):
            hit_records.append(rec)
            hits.append({"score": round(score, 3), **rec.to_dict()})

    if args.source in ("off", "all") or barcode:
        try:
            off_recs = lookup_openfoodfacts(query=query, barcode=barcode, limit=args.limit)
        except Exception as exc:
            print(f"warning: Open Food Facts lookup failed: {exc}", file=sys.stderr)
            off_recs = []
        for rec in off_recs:
            hit_records.append(rec)
            hits.append({"score": 1.0 if barcode else None, **rec.to_dict()})

    if args.save_db and hit_records:
        conn = init_nutrition_db(db_path)
        try:
            upsert_foods(conn, [hit_records[0]])
        finally:
            conn.close()
        print(f"Saved top hit '{hit_records[0].name}' to {db_path}", file=sys.stderr)

    if args.add_to_pantry and hit_records:
        target = Path(args.add_to_pantry).expanduser()
        save_food_to_pantry(target, hit_records[0])
        print(f"Added top hit '{hit_records[0].name}' to {target}", file=sys.stderr)

    if args.json:
        print(json.dumps(hits, indent=2, ensure_ascii=False))
        return 0 if hits else 1

    if not hits:
        print("No matching ingredients found.")
        return 1

    for i, item in enumerate(hits, start=1):
        p = item.get("per_100g") or {}
        score_str = f"[{item['score']:.2f}] " if item.get("score") is not None else ""
        print(f"{i}. {score_str}{item['name']} (id={item['id']})")
        print(
            f"   Per 100 g: {p.get('calories', '-')} kcal | "
            f"P {p.get('proteinContent', '-')} g | "
            f"C {p.get('carbohydrateContent', '-')} g | "
            f"F {p.get('fatContent', '-')} g | "
            f"Fiber {p.get('fiberContent', '-')} g | "
            f"Na {p.get('sodiumContent', '-')} mg"
        )
        print(f"   Source: {item.get('source', '')}")
    return 0


def _update_schema_nutrition_jsonld(
    schema_dict: dict[str, Any],
    profile: dict[str, Any],
) -> dict[str, Any]:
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


def _cmd_compute(args: argparse.Namespace) -> int:
    recipe_path = Path(args.recipe_file).expanduser()
    if not recipe_path.is_file():
        print(f"error: recipe file not found: {recipe_path}", file=sys.stderr)
        return 2

    raw_text = recipe_path.read_text(encoding="utf-8")
    schema_dict, detected_fmt = load_schema_recipe(
        raw_text,
        fmt=args.format or None,
        filename=str(recipe_path),
    )
    model = schema_to_saffron_model(schema_dict)
    engine = NutritionLookupEngine(
        db_path=_resolve_db_arg(args.db),
        pantry_path=Path(args.pantry).expanduser() if args.pantry else None,
    )
    total_w = parse_weight_grams(args.total_weight) if args.total_weight else None
    serv_w = parse_weight_grams(args.serving_weight) if args.serving_weight else None
    profile = compute_recipe_nutrition_from_ingredients(
        list(model.get("ingredients") or []),
        base_servings=float(model.get("base_servings") or 4.0),
        yield_unit=str(model.get("yield_unit") or "servings"),
        engine=engine,
        total_weight_g=total_w,
        serving_weight_g=serv_w,
        nutrient_fields=DEFAULT_NUTRITION_FIELDS,
    )

    if args.write or args.output:
        updated = _update_schema_nutrition_jsonld(schema_dict, profile)
        out_path = Path(args.output).expanduser() if args.output else recipe_path
        out_path.write_text(json.dumps(updated, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"Wrote computed nutrition JSON-LD to {out_path}", file=sys.stderr)

    if args.json:
        print(json.dumps({"format": detected_fmt, "recipe": model["title"], "profile": profile}, indent=2, ensure_ascii=False))
        return 0

    cov = profile["coverage"]
    print(f"Recipe: {model['title']} ({detected_fmt})")
    print(
        f"Weight: {profile.get('total_weight_g') or 0:.1f} g "
        f"({profile.get('weight_source')}) · Coverage: {cov['matched']}/{cov['scalable']} matched"
        + (f", {cov['skipped']} skipped" if cov["skipped"] else "")
        + (f", {cov['qualitative']} qualitative" if cov["qualitative"] else "")
        + (f", {cov['unmatched']} unmatched" if cov["unmatched"] else "")
    )
    print(f"Source: {profile['nutrition_source']}")
    print("\nIngredient breakdown:")
    for row in profile["ingredient_breakdown"]:
        status = row["status"]
        amt = row["amount_raw"] or "—"
        if status == "matched":
            kcal = row["nutrients"].get("calories", 0.0)
            print(
                f"  [OK] {amt:10s} {row['name']} -> {row['food_name']} "
                f"({row['grams']:.1f} g, {row['weight_reason']}, {kcal:.0f} kcal)"
            )
        else:
            print(f"  [--] {amt:10s} {row['name']} ({status})")
    print("\nPer 100 g:")
    print("  " + " | ".join(f"{it['label']}: {it['formatted']}" for it in profile["nutrients_per_100g"]))
    print(f"\n{profile['per'].capitalize()}:")
    print("  " + " | ".join(f"{it['label']}: {it['formatted']}" for it in profile["nutrients_per_serving"]))
    print("\nWhole recipe total:")
    print("  " + " | ".join(f"{it['label']}: {it['formatted']}" for it in profile["nutrients_total"]))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="doxtr-saffron",
        description="Doxtr Saffron nutrition database and recipe utilities.",
    )
    sub = parser.add_subparsers(dest="group", required=True)
    nutr = sub.add_parser("nutrition", help="Manage ingredient nutrition DB and compute recipe macros.")
    n_sub = nutr.add_subparsers(dest="action", required=True)

    p_info = n_sub.add_parser("info", help="Show active bundled, SQLite, and pantry database stats.")
    p_info.add_argument("--db", help="Path to SQLite nutrition DB.")
    p_info.add_argument("--pantry", help="Path to project pantry.json / pantry.yaml.")
    p_info.add_argument("--json", action="store_true", help="Output JSON.")
    p_info.set_defaults(func=_cmd_info)

    p_imp = n_sub.add_parser("import", help="Import USDA FDC, BLS 4.0, JSON/YAML, or CSV data into SQLite.")
    p_imp.add_argument(
        "--source",
        required=True,
        choices=["usda-foundation", "usda-sr-legacy", "bls", "json", "csv"],
        help="Source dataset format.",
    )
    p_imp.add_argument("--file", help="Path to local dataset file (.zip, .json, .csv, .tsv, .xlsx, .yaml).")
    p_imp.add_argument("--download", action="store_true", help="Download latest USDA dataset automatically.")
    p_imp.add_argument("--db", help="Destination SQLite nutrition DB path.")
    p_imp.set_defaults(func=_cmd_import)

    p_lkp = n_sub.add_parser("lookup", help="Search local DBs or Open Food Facts.")
    p_lkp.add_argument("query", nargs="*", help="Ingredient query string.")
    p_lkp.add_argument("--barcode", help="Open Food Facts EAN/UPC barcode.")
    p_lkp.add_argument("--source", choices=["local", "off", "all"], default="local", help="Search source.")
    p_lkp.add_argument("--db", help="Path to SQLite nutrition DB.")
    p_lkp.add_argument("--pantry", help="Path to project pantry.json / pantry.yaml.")
    p_lkp.add_argument("--limit", type=int, default=5, help="Max results per source.")
    p_lkp.add_argument("--add-to-pantry", help="Save the top hit to a pantry.json / pantry.yaml file.")
    p_lkp.add_argument("--save-db", action="store_true", help="Upsert the top hit into the SQLite DB.")
    p_lkp.add_argument("--json", action="store_true", help="Output JSON.")
    p_lkp.set_defaults(func=_cmd_lookup)

    p_cmp = n_sub.add_parser("compute", help="Compute recipe nutrition directly from ingredients.")
    p_cmp.add_argument("recipe_file", help="Path to schema.org recipe file (.jsonld, .ttl, .html, etc.).")
    p_cmp.add_argument("--format", help="Explicit input format override.")
    p_cmp.add_argument("--db", help="Path to SQLite nutrition DB.")
    p_cmp.add_argument("--pantry", help="Path to project pantry.json / pantry.yaml.")
    p_cmp.add_argument("--total-weight", help="Explicit cooked total weight (e.g. '875 g').")
    p_cmp.add_argument("--serving-weight", help="Explicit single serving weight (e.g. '219 g').")
    p_cmp.add_argument("--write", action="store_true", help="Write computed NutritionInformation back to recipe file.")
    p_cmp.add_argument("--output", help="Write updated JSON-LD recipe to a separate output file.")
    p_cmp.add_argument("--json", action="store_true", help="Output JSON.")
    p_cmp.set_defaults(func=_cmd_compute)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


__all__ = ["build_parser", "main"]
