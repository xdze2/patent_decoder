"""Paths and category config shared by the scripts."""

import tomllib
from pathlib import Path

DATA = Path("data")
CACHE = DATA / "cache"  # shared by all categories: a patent is downloaded once
INQ, PDF, THUMB, TEXT = CACHE / "inquiry", CACHE / "pdf", CACHE / "thumb", CACHE / "text"


def load_categories() -> dict:
    return tomllib.loads(Path("categories.toml").read_text())


def category(slug: str) -> dict:
    cats = load_categories()
    if slug not in cats:
        raise SystemExit(f"unknown category '{slug}', known: {', '.join(cats)}")
    return cats[slug] | {"slug": slug, "dir": DATA / slug}
