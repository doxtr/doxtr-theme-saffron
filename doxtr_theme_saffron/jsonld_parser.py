"""Native Sphinx ``SourceParser`` for standalone ``schema.org/Recipe`` ``.jsonld`` files.

Allows dropping a single ``<slug>.jsonld`` recipe file into any chapter folder
(using ``:glob:`` in ``index.rst``) to render full Saffron pages across HTML5,
EPUB3, LuaLaTeX PDF, Confluence, Hugo, and plain text without ``.rst`` wrappers.
"""

from __future__ import annotations

import fnmatch
import re
from pathlib import Path
from typing import Any, Sequence

from docutils import nodes
from sphinx.parsers import Parser

from .directives import build_recipe_card_from_schema
from .schema_recipe import load_schema_recipe

_SKIP_SCAN_DIRS = frozenset(
    {
        "_build",
        "build",
        ".git",
        ".pi",
        "node_modules",
        "master-repo",
        "__pycache__",
        ".pytest_cache",
    }
)

_RST_JSONLD_REF_RE = re.compile(
    r"(?::file:\s*|^\s*\.\.\s+recipe::\s+)(?P<path>[^\s'\"]+\.jsonld)\b",
    re.MULTILINE,
)


def _is_excluded(rel_posix: str, patterns: Sequence[str]) -> bool:
    parts = rel_posix.split("/")
    if any(p in _SKIP_SCAN_DIRS for p in parts):
        return True
    for pat in patterns:
        norm = str(pat or "").strip().strip("/")
        if not norm:
            continue
        if fnmatch.fnmatch(rel_posix, norm) or fnmatch.fnmatch(parts[0], norm):
            return True
    return False


def find_rst_referenced_jsonld(
    srcdir: Path,
    existing_excludes: Sequence[str] = (),
) -> list[str]:
    """Return sorted relative POSIX paths for ``.jsonld`` files already wrapped by ``.rst``.

    Prevents Sphinx ``multiple files found for the document`` and
    ``document isn't included in any toctree`` warnings for legacy projects
    that pair ``foo.rst`` with ``foo.jsonld`` or use ``.. recipe:: :file: bar.jsonld``.
    """
    root = Path(srcdir).resolve()
    if not root.is_dir():
        return []

    found: set[str] = set()
    for rst_path in root.rglob("*.rst"):
        try:
            rel_rst = rst_path.relative_to(root).as_posix()
        except ValueError:
            continue
        if _is_excluded(rel_rst, existing_excludes):
            continue

        # Rule 1: sibling <stem>.rst + <stem>.jsonld
        sibling = rst_path.with_suffix(".jsonld")
        if sibling.is_file():
            try:
                found.add(sibling.resolve().relative_to(root).as_posix())
            except ValueError:
                pass

        # Rule 2: explicit :file: <path>.jsonld or .. recipe:: <path>.jsonld
        try:
            text = rst_path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for match in _RST_JSONLD_REF_RE.finditer(text):
            raw_ref = match.group("path").strip()
            candidate = (rst_path.parent / raw_ref).resolve()
            if not candidate.is_file():
                continue
            try:
                rel_jsonld = candidate.relative_to(root).as_posix()
            except ValueError:
                continue
            if not _is_excluded(rel_jsonld, existing_excludes):
                found.add(rel_jsonld)

    return sorted(found)


class JsonLdRecipeParser(Parser):
    """Sphinx parser turning standalone ``.jsonld`` ``schema.org/Recipe`` files into documents."""

    supported = ("saffron-recipe",)

    def parse(self, inputstring: str, document: nodes.document) -> None:
        env: Any = document.settings.env
        source_path = Path(str(env.doc2path(env.docname)))
        schema_dict, detected_fmt = load_schema_recipe(
            inputstring,
            fmt="json-ld",
            filename=str(source_path),
        )
        card, model = build_recipe_card_from_schema(
            env,
            schema_dict,
            detected_fmt=detected_fmt,
            source_file=source_path if source_path.is_file() else None,
        )
        # Distinct section ID avoids duplicate-ID errors with card["ids"] = [model["id"]]
        sec = nodes.section(ids=[f"doc-{model['id']}"])
        sec += nodes.title(text=str(model["title"]))
        sec += card
        document += sec


__all__ = ["JsonLdRecipeParser", "find_rst_referenced_jsonld"]
